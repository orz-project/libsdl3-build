"""Configure, build, install, package, and orchestrate the Ubuntu container."""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from . import ROOT
from .config import SdlSource, load_build_config, load_profile, load_source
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


def _build_identity(spec: SdlSource, compiler: str) -> str:
    digest = hashlib.sha256(spec.commit.encode())
    digest.update(compiler.encode())
    for name in (
        "build-config.json",
        "Dockerfile",
        "targets.json",
        "libsdl3_build/builder.py",
        "libsdl3_build/config.py",
    ):
        digest.update((ROOT / name).read_bytes())
    return digest.hexdigest()[:16]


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


def build_target(*, sdl_commit: str | None = None) -> dict:
    require_build_container()
    target = load_profile()
    source_spec = load_source()
    if sdl_commit is not None:
        source_spec = resolve_commit(sdl_commit, source_spec)
    config = load_build_config()
    require_executable("cmake")
    require_executable("ninja")
    require_executable("clang")
    llvm_ar = require_executable("llvm-ar")
    llvm_ranlib = require_executable("llvm-ranlib")
    llvm_nm = require_executable("llvm-nm")
    require_executable("llvm-strip")

    compiler = capture_cmd(["clang", "--version"]).splitlines()[0]
    target_build_dir = ROOT / "build" / target.name
    build_root = target_build_dir / _build_identity(source_spec, compiler)
    build_dir = build_root / "cmake"
    install_root = build_root / "stage"
    job_count = available_cpu_count()

    with target_lock(ROOT / "build", target.name):
        source = fetch_source(source_spec)
        if read_source_version(source) != source_spec.version:
            raise RuntimeError("SDL source version does not match dependencies.json")
        build_dir.mkdir(parents=True, exist_ok=True)
        options = config["cmakeOptions"]
        build_type = config["buildType"]
        c_flags = [
            *config["cflags"],
            f"-march={config['march']}",
            f"-flto={config['lto']}",
            f"-ffile-prefix-map={ROOT}=.",
        ]
        ld_flags = [
            "-fuse-ld=lld",
            f"-flto={config['lto']}",
            *(flag.replace("{jobs}", str(job_count)) for flag in config["ldflags"]),
        ]
        cmake_args = [
            "cmake",
            "-S",
            source,
            "-B",
            build_dir,
            "-G",
            "Ninja",
            "-DCMAKE_C_COMPILER=clang",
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
            f"-DCMAKE_C_FLAGS={shlex.join(c_flags)}",
            f"-DCMAKE_C_FLAGS_{build_type.upper()}=",
            f"-DCMAKE_EXE_LINKER_FLAGS={shlex.join(ld_flags)}",
            f"-DCMAKE_SHARED_LINKER_FLAGS={shlex.join(ld_flags)}",
            "-DSDL_VENDOR_INFO=NullPlayer",
        ]
        cmake_args.extend(f"-D{name}={value}" for name, value in options.items())
        run_cmd(cmake_args, cwd=ROOT)
        run_cmd(["cmake", "--build", build_dir, "--parallel", str(job_count)], cwd=ROOT)

        if install_root.exists():
            shutil.rmtree(install_root)
        install_root.mkdir(parents=True)
        environment = os.environ.copy()
        environment["DESTDIR"] = str(install_root)
        run_cmd(["cmake", "--install", build_dir], cwd=ROOT, env=environment)

        prefix = install_root / "usr" / "local"
        library = prefix / "lib" / target.library
        if not library.is_file():
            raise RuntimeError(f"SDL shared library was not installed: {library}")
        run_cmd(["llvm-strip", "--strip-unneeded", library.resolve()], cwd=ROOT)

        config_header = build_dir / f"include-config-{build_type.lower()}" / "build_config" / "SDL_build_config.h"
        features = _check_build_config_header(config_header)
        artifact, report = package_target(prefix, source_spec)
        _prune_stale_build_dirs(target_build_dir, build_root.name)
        return {
            "artifact": str(artifact.relative_to(ROOT)),
            "version": source_spec.version,
            "revision": source_spec.revision,
            "artifactId": source_spec.artifact_id,
            "commit": source_spec.commit,
            "features": features,
            "verification": report,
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


def run_in_container(*, sdl_commit: str | None = None, root: Path = ROOT) -> None:
    command = ["build"]
    if sdl_commit is not None:
        command.extend(["--sdl-commit", sdl_commit])
    run_container_command(command, root=root)


