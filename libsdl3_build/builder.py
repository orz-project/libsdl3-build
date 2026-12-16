"""Configure, build, install, package, and orchestrate the Ubuntu container."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from . import ROOT
from .config import (
    SdlSource,
    TargetProfile,
    load_build_config,
    load_exported_symbols,
    load_profile,
    load_source,
)
from .locks import target_lock
from .package import package_target
from .parallelism import available_cpu_count
from .process import (
    capture_cmd,
    require_build_container,
    require_executable,
    run_cmd,
)
from .sources import fetch_source, read_source_version, resolve_commit
from .verify import _check_build_config_header


def _build_identity(
    spec: SdlSource,
    compiler: str,
    target: TargetProfile,
    config: dict,
    exported_symbols: list[str],
) -> str:
    payload: dict[str, object] = {
        "identityVersion": 3,
        "commit": spec.commit,
        "target": target.name,
        "compiler": compiler,
        "dockerfileSha256": hashlib.sha256((ROOT / "Dockerfile").read_bytes()).hexdigest(),
        "buildConfig": config,
        "exportedSymbols": exported_symbols,
        "disableDynapi": True,
    }
    if target.system == "windows":
        payload["toolchainSha256"] = hashlib.sha256(
            (ROOT / "toolchains/windows-x64-mingw-clang.cmake").read_bytes()
        ).hexdigest()
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def _configure_identity(
    source_fingerprint: str,
    job_count: int,
    cmake_args: list[str | Path],
    environment: dict[str, str],
) -> str:
    payload = {
        "sourceFingerprint": source_fingerprint,
        "jobCount": job_count,
        "arguments": [str(argument) for argument in cmake_args],
        "environment": {
            name: value
            for name, value in environment.items()
            if name not in {"HOSTNAME", "SHLVL", "_"}
        },
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _format_linux_version_script(symbols: list[str]) -> str:
    body = "\n".join(f"    {symbol};" for symbol in symbols)
    return f"SDL3_0.0.0 {{\n  global:\n{body}\n  local: *;\n}};\n"


def _format_windows_def(symbols: list[str]) -> str:
    body = "\n".join(f"    {symbol}" for symbol in symbols)
    return f"LIBRARY SDL3.dll\nEXPORTS\n{body}\n"


def _disable_sdl_dynapi(header_text: str) -> str:
    updated, count = re.subn(
        r"^(#define\s+SDL_DYNAMIC_API\s+)1(\s*)$",
        r"\g<1>0\2",
        header_text,
        flags=re.MULTILINE,
    )
    if count != 1:
        raise RuntimeError("Could not disable SDL_DYNAMIC_API in staged SDL_dynapi.h")
    return updated


def _prepare_staged_source(
    source: Path,
    staged_source: Path,
    target: TargetProfile,
    exported_symbols: list[str],
) -> Path:
    source_stat = source.stat()
    fingerprint = hashlib.sha256(
        json.dumps(
            {
                "source": str(source),
                "sourceDevice": source_stat.st_dev,
                "sourceInode": source_stat.st_ino,
                "sourceChangeTimeNs": source_stat.st_ctime_ns,
                "target": target.name,
                "exportedSymbols": exported_symbols,
                "disableDynapi": True,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    marker = staged_source / ".staged"
    if marker.is_file() and marker.read_text(encoding="utf-8") == fingerprint:
        return staged_source

    staged_source.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".src-staging-", dir=staged_source.parent))
    backup: Path | None = None
    promoted = False
    dynapi_header_written = False
    version_script_written = False
    try:
        for dirpath, dirnames, filenames in os.walk(source):
            dirnames[:] = [name for name in dirnames if name != ".git"]
            current = Path(dirpath)
            rel_dir = current.relative_to(source)
            dst_dir = temporary / rel_dir
            dst_dir.mkdir(parents=True, exist_ok=True)
            for filename in filenames:
                src_file = current / filename
                dst_file = dst_dir / filename
                rel_posix = src_file.relative_to(source).as_posix()
                if rel_posix == "src/dynapi/SDL_dynapi.h":
                    dst_file.write_text(
                        _disable_sdl_dynapi(src_file.read_text(encoding="utf-8")),
                        encoding="utf-8",
                    )
                    dynapi_header_written = True
                elif target.system == "linux" and rel_posix == "src/dynapi/SDL_dynapi.sym":
                    dst_file.write_text(
                        _format_linux_version_script(exported_symbols),
                        encoding="utf-8",
                    )
                    version_script_written = True
                elif src_file.is_symlink():
                    os.symlink(os.readlink(src_file), dst_file)
                else:
                    try:
                        os.link(src_file, dst_file)
                    except OSError:
                        shutil.copy2(src_file, dst_file)

        if not dynapi_header_written:
            raise RuntimeError(f"Missing src/dynapi/SDL_dynapi.h in SDL source: {source}")
        if target.system == "linux" and not version_script_written:
            raise RuntimeError(f"Missing src/dynapi/SDL_dynapi.sym in SDL source: {source}")

        (temporary / ".staged").write_text(fingerprint, encoding="utf-8")
        if staged_source.exists():
            backup = Path(tempfile.mkdtemp(prefix=".src-old-", dir=staged_source.parent))
            backup.rmdir()
            staged_source.replace(backup)
        try:
            temporary.replace(staged_source)
            promoted = True
        except BaseException:
            if backup is not None:
                backup.replace(staged_source)
                backup = None
            raise
    finally:
        if temporary.exists():
            shutil.rmtree(temporary, ignore_errors=True)
        if promoted and backup is not None and backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
    return staged_source


def _write_windows_def(def_path: Path, exported_symbols: list[str]) -> Path:
    content = _format_windows_def(exported_symbols)
    if not def_path.is_file() or def_path.read_text(encoding="utf-8") != content:
        def_path.parent.mkdir(parents=True, exist_ok=True)
        def_path.write_text(content, encoding="utf-8")
    return def_path


def _prune_stale_build_dirs(target_build_dir: Path, keep_name: str) -> None:
    if not target_build_dir.is_dir():
        return
    for entry in target_build_dir.iterdir():
        if (
            entry.name == keep_name
            or re.fullmatch(r"[0-9a-f]{16}", entry.name) is None
            or not entry.is_dir()
        ):
            continue
        shutil.rmtree(entry)


def build_target(*, target_name: str = "linux-x64", sdl_commit: str | None = None) -> dict:
    require_build_container()
    target = load_profile(target_name)
    source_spec = load_source()
    if sdl_commit is not None:
        source_spec = resolve_commit(sdl_commit, source_spec)
    config = load_build_config(target=target)
    exported_symbols = load_exported_symbols(target=target)
    require_executable("cmake")
    require_executable("ninja")
    require_executable("clang")
    ccache = require_executable("ccache")
    llvm_ar = require_executable("llvm-ar")
    llvm_ranlib = require_executable("llvm-ranlib")
    llvm_nm = require_executable("llvm-nm")
    require_executable("llvm-strip")

    compiler = capture_cmd(["clang", "--version"]).splitlines()[0]
    target_build_dir = ROOT / "build" / target.name
    build_root = target_build_dir / _build_identity(
        source_spec, compiler, target, config, exported_symbols
    )
    staged_source_dir = build_root / "src"
    build_dir = build_root / "cmake"
    install_root = build_root / "stage"
    job_count = available_cpu_count()
    total_start = time.monotonic()

    with target_lock(ROOT / "build", target.name):
        stage_start = time.monotonic()
        source = fetch_source(source_spec)
        if read_source_version(source) != source_spec.version:
            raise RuntimeError("SDL source version does not match dependencies.json")
        fetch_seconds = round(time.monotonic() - stage_start, 3)

        stage_start = time.monotonic()
        staged_source = _prepare_staged_source(
            source, staged_source_dir, target, exported_symbols
        )
        stage_seconds = round(time.monotonic() - stage_start, 3)

        ccache_dir = ROOT / ".cache" / "ccache"
        ccache_dir.mkdir(parents=True, exist_ok=True)
        build_env = os.environ.copy()
        build_env["CCACHE_DIR"] = str(ccache_dir)
        build_env["CCACHE_BASEDIR"] = str(build_root)
        build_env["CCACHE_NOHASHDIR"] = "true"
        build_env["CCACHE_SLOPPINESS"] = (
            "pch_defines,time_macros,include_file_mtime,include_file_ctime"
        )

        options = config["cmakeOptions"]
        build_type = config["buildType"]
        c_flags = [
            *config["cflags"],
            f"-march={config['march']}",
            f"-flto={config['lto']}",
            f"-ffile-prefix-map={staged_source}=sdl-src",
            f"-ffile-prefix-map={ROOT}=.",
        ]
        exe_ld_flags = [
            "-fuse-ld=lld",
            f"-flto={config['lto']}",
            *(flag.replace("{jobs}", str(job_count)) for flag in config["ldflags"]),
        ]
        shared_ld_flags = list(exe_ld_flags)
        if target.system == "windows":
            c_flags.append("-DSDL_DECLSPEC=")
            def_path = _write_windows_def(build_root / "SDL3.def", exported_symbols)
            shared_ld_flags.append(f"-Wl,--Xlink=/def:{def_path}")

        stage_start = time.monotonic()
        source_fingerprint = (staged_source / ".staged").read_text(encoding="utf-8")
        cmake_args = [
            "cmake",
            "-S",
            staged_source,
            "-B",
            build_dir,
            "-G",
            "Ninja",
            "-DCMAKE_C_COMPILER=clang",
            # SDL checks SDL_CCACHE after creating its shared library target.
            f"-DCMAKE_C_COMPILER_LAUNCHER={ccache}",
            f"-DCMAKE_CXX_COMPILER_LAUNCHER={ccache}",
            "-DCMAKE_LINKER=lld",
            f"-DCMAKE_AR={llvm_ar}",
            f"-DCMAKE_RANLIB={llvm_ranlib}",
            f"-DCMAKE_NM={llvm_nm}",
            f"-DCMAKE_C_COMPILER_AR={llvm_ar}",
            f"-DCMAKE_C_COMPILER_RANLIB={llvm_ranlib}",
            f"-DCMAKE_BUILD_TYPE={build_type}",
            "-DCMAKE_INSTALL_PREFIX=/usr/local",
            "-DCMAKE_INSTALL_LIBDIR=lib",
            "-DCMAKE_SKIP_INSTALL_RPATH=ON",
            "-DSDL_CCACHE=ON",
            f"-DSDL_REVISION=SDL-{source_spec.version}-{source_spec.commit[:7]}",
            f"-DCMAKE_C_FLAGS={shlex.join(c_flags)}",
            f"-DCMAKE_C_FLAGS_{build_type.upper()}=",
            f"-DCMAKE_EXE_LINKER_FLAGS={shlex.join(exe_ld_flags)}",
            f"-DCMAKE_SHARED_LINKER_FLAGS={shlex.join(shared_ld_flags)}",
        ]
        if target.system == "windows":
            cmake_args.extend(
                [
                    f"-DCMAKE_TOOLCHAIN_FILE={ROOT / 'toolchains/windows-x64-mingw-clang.cmake'}",
                    f"-DCMAKE_CXX_FLAGS={shlex.join(c_flags)} -nostdlib++",
                    f"-DCMAKE_CXX_FLAGS_{build_type.upper()}=",
                ]
            )
        cmake_args.extend(f"-D{name}={value}" for name, value in options.items())

        configure_marker = build_dir / ".configured"
        cached_marker = (
            configure_marker.read_text(encoding="utf-8") if configure_marker.is_file() else ""
        )
        expected_marker = (
            f"{_configure_identity(source_fingerprint, job_count, cmake_args, build_env)}\n"
        )
        if build_dir.is_dir() and cached_marker != expected_marker:
            # Objects may have newer timestamps than files in a repaired checkout.
            shutil.rmtree(build_dir)
        configure_skipped = (
            (build_dir / "build.ninja").is_file()
            and (build_dir / "CMakeCache.txt").is_file()
            and cached_marker == expected_marker
        )
        if not configure_skipped:
            build_dir.mkdir(parents=True, exist_ok=True)
            configure_marker.unlink(missing_ok=True)
            run_cmd(cmake_args, cwd=ROOT, env=build_env)
            configure_marker.write_text(expected_marker, encoding="utf-8")
        configure_seconds = round(time.monotonic() - stage_start, 3)

        stage_start = time.monotonic()
        run_cmd(
            ["cmake", "--build", build_dir, "--parallel", str(job_count)],
            cwd=ROOT,
            env=build_env,
        )
        build_seconds = round(time.monotonic() - stage_start, 3)

        stage_start = time.monotonic()
        if install_root.exists():
            shutil.rmtree(install_root)
        install_root.mkdir(parents=True)
        install_env = build_env.copy()
        install_env["DESTDIR"] = str(install_root)
        run_cmd(["cmake", "--install", build_dir], cwd=ROOT, env=install_env)

        prefix = install_root / "usr" / "local"
        library = prefix / target.library_dir / target.library
        if not library.is_file():
            raise RuntimeError(f"SDL shared library was not installed: {library}")
        resolved_library = library.resolve()
        run_cmd(["llvm-strip", "--strip-unneeded", resolved_library], cwd=ROOT)
        uncompressed_bytes = resolved_library.stat().st_size
        install_seconds = round(time.monotonic() - stage_start, 3)

        stage_start = time.monotonic()
        config_header = build_dir / f"include-config-{build_type.lower()}" / "build_config" / "SDL_build_config.h"
        features = _check_build_config_header(config_header, target)
        artifact, report = package_target(prefix, source_spec, target)
        compressed_bytes = artifact.stat().st_size if artifact.is_file() else 0
        package_seconds = round(time.monotonic() - stage_start, 3)

        _prune_stale_build_dirs(target_build_dir, build_root.name)
        total_seconds = round(time.monotonic() - total_start, 3)
        return {
            "artifact": str(artifact.relative_to(ROOT)),
            "target": target.name,
            "version": source_spec.version,
            "revision": source_spec.revision,
            "artifactId": source_spec.artifact_id,
            "commit": source_spec.commit,
            "features": features,
            "verification": report,
            "metrics": {
                "configureSkipped": configure_skipped,
                "exportedSymbolCount": len(exported_symbols),
                "uncompressedBytes": uncompressed_bytes,
                "compressedBytes": compressed_bytes,
                "fetchSeconds": fetch_seconds,
                "stageSeconds": stage_seconds,
                "configureSeconds": configure_seconds,
                "buildSeconds": build_seconds,
                "installSeconds": install_seconds,
                "packageSeconds": package_seconds,
                "totalSeconds": total_seconds,
            },
        }


def container_image_identity(
    root: Path = ROOT, *, now: datetime | None = None
) -> tuple[str, str]:
    identity = hashlib.sha256((root / "Dockerfile").read_bytes()).hexdigest()
    tag = f"local-{(now or datetime.now().astimezone()).strftime('%Y%m%d%H%M')}"
    return identity, f"libsdl3-build:{tag}"


def _find_matching_container_image(
    identity: str, *, root: Path = ROOT
) -> str | None:
    try:
        listed = capture_cmd(
            [
                "docker",
                "image",
                "ls",
                "--filter",
                f"label=org.libsdl3-build.identity={identity}",
                "--format",
                "{{.Repository}}:{{.Tag}}",
            ],
            cwd=root,
        )
    except subprocess.CalledProcessError as error:
        raise RuntimeError("Could not query local container images") from error
    candidates = sorted(
        (
            line.strip()
            for line in listed.splitlines()
            if re.fullmatch(r"libsdl3-build:local-\d{12}", line.strip())
        ),
        reverse=True,
    )
    return candidates[0] if candidates else None


def build_container_image(*, root: Path = ROOT) -> str:
    """Reuse a matching local image or build one with a minute-based tag."""
    require_executable("docker")
    identity, image = container_image_identity(root)
    existing = _find_matching_container_image(identity, root=root)
    if existing is not None:
        return existing
    run_cmd(
        [
            "docker",
            "build",
            "--label",
            f"org.libsdl3-build.identity={identity}",
            "-t",
            image,
            ".",
        ],
        cwd=root,
    )
    return image


def run_container_command(command: list[str], *, root: Path = ROOT) -> None:
    """Run a module command with the project mounted."""
    root = root.resolve()
    image = build_container_image(root=root)
    run_cmd(
        [
            "docker",
            "run",
            "--rm",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--env",
            "HOME=/tmp",
            "--workdir",
            "/workspace",
            "-v",
            f"{root}:/workspace",
            image,
            *command,
        ],
        cwd=root,
    )


def run_in_container(
    *, target_name: str = "linux-x64", sdl_commit: str | None = None, root: Path = ROOT
) -> None:
    command = ["build", "--target", target_name]
    if sdl_commit is not None:
        command.extend(["--sdl-commit", sdl_commit])
    run_container_command(command, root=root)


