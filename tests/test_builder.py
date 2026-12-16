from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from libsdl3_build import builder
from libsdl3_build.builder import (
    build_container_image,
    run_container_command,
    run_in_container,
)
from libsdl3_build.config import SdlSource, TargetProfile


class BuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for rel in (
            "linux-build-config.json",
            "windows-build-config.json",
            "Dockerfile",
            "targets.json",
            "toolchains/windows-x64-mingw-clang.cmake",
            "libsdl3_build/builder.py",
            "libsdl3_build/config.py",
        ):
            target = self.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(rel, encoding="utf-8")
        self.source_dir = self.root / "src/SDL"
        (self.source_dir / "src/dynapi").mkdir(parents=True, exist_ok=True)
        (self.source_dir / "src/dynapi/SDL_dynapi.h").write_text(
            "#ifndef SDL_DYNAMIC_API\n#define SDL_DYNAMIC_API 1\n#endif\n",
            encoding="utf-8",
        )
        (self.source_dir / "src/dynapi/SDL_dynapi.sym").write_text(
            "SDL3_0.0.0 {\n  global:\n    SDL_Everything;\n  local: *;\n};\n",
            encoding="utf-8",
        )
        (self.source_dir / "CMakeLists.txt").write_text("project(SDL3)\n", encoding="utf-8")
        self.exported_symbols = ["SDL_Init", "SDL_Quit"]
        self.source_spec = SdlSource(
            repository="https://github.com/libsdl-org/SDL.git",
            tag="release-3.4.22",
            version="3.4.22",
            commit="a" * 40,
            date="2026-11-30T16:26:57-08:00",
        )
        self.target = TargetProfile(
            name="linux-x64",
            system="linux",
            cpu="x86_64",
            library="libSDL3.so.0",
            library_dir="lib",
            glibc_max=(2, 43),
        )
        self.config = {
            "buildType": "MinSizeRel",
            "march": "x86-64-v2",
            "lto": "full",
            "cflags": ["-Oz", "-fno-ident"],
            "ldflags": [
                "-Wl,-z,pack-relative-relocs",
                "-Wl,--threads={jobs}",
                "-Wl,--lto-partitions={jobs}",
            ],
            "cmakeOptions": {"CMAKE_INTERPROCEDURAL_OPTIMIZATION": "OFF"},
        }

    def test_staged_source_is_refreshed_when_cached_checkout_is_replaced(self) -> None:
        staged = self.root / "build/src"
        original = self.source_dir / "CMakeLists.txt"
        builder._prepare_staged_source(
            self.source_dir, staged, self.target, self.exported_symbols
        )

        # A write through a hard link also changes the existing staged file.
        original.write_text("polluted\n", encoding="utf-8")
        self.assertEqual((staged / "CMakeLists.txt").read_text(), "polluted\n")

        # fetch_source replaces a damaged checkout under the same path.
        old_source = self.source_dir.with_name("old-source")
        self.source_dir.rename(old_source)
        shutil.copytree(old_source, self.source_dir)
        original.write_text("project(SDL3)\n", encoding="utf-8")
        shutil.rmtree(old_source)

        builder._prepare_staged_source(
            self.source_dir, staged, self.target, self.exported_symbols
        )
        self.assertEqual((staged / "CMakeLists.txt").read_text(), "project(SDL3)\n")

    def test_staged_source_replacement_failure_restores_previous_directory(self) -> None:
        staged = self.root / "build/src"
        builder._prepare_staged_source(
            self.source_dir, staged, self.target, self.exported_symbols
        )
        original_marker = (staged / ".staged").read_text()
        original_replace = Path.replace

        def fail_promotion(path, target):
            if path.name.startswith(".src-staging-"):
                raise OSError("promotion failed")
            return original_replace(path, target)

        with patch.object(Path, "replace", fail_promotion):
            with self.assertRaisesRegex(OSError, "promotion failed"):
                builder._prepare_staged_source(
                    self.source_dir, staged, self.target, ["SDL_Init"]
                )

        self.assertEqual((staged / ".staged").read_text(), original_marker)
        self.assertIn("SDL_Quit;", (staged / "src/dynapi/SDL_dynapi.sym").read_text())
        self.assertEqual(list(staged.parent.glob(".src-*")), [])

    def test_build_target_configures_explicit_full_lto_clears_minsizerel_override_and_prunes_stale_dirs(
        self,
    ) -> None:
        target_build_dir = self.root / "build/linux-x64"
        stale_dir = target_build_dir / "deadbeef00000000"
        stale_dir.mkdir(parents=True)
        (stale_dir / "old.txt").write_text("stale", encoding="utf-8")

        captured_commands: list[list[str | Path]] = []
        checked_headers: list[Path] = []

        def fake_capture(cmd, *, cwd=None, env=None):
            if cmd[:2] == ["clang", "--version"]:
                return "Ubuntu clang version 21.1.8\n"
            raise AssertionError(f"Unexpected capture command: {cmd}")

        def fake_run(cmd, *, cwd=None, env=None):
            captured_commands.append(list(cmd))
            if cmd[0] == "cmake" and "--install" in cmd:
                destdir = Path(env["DESTDIR"])
                lib = destdir / "usr/local/lib/libSDL3.so.0"
                lib.parent.mkdir(parents=True, exist_ok=True)
                lib.write_bytes(b"elf")

        def fake_check_header(path: Path, target: TargetProfile) -> dict:
            checked_headers.append(path)
            return {"vulkan": True}

        with (
            patch.dict(
                os.environ,
                {
                    "LIBSDL3_BUILD_CONTAINER": "1",
                    "HOSTNAME": "stable-runner",
                    "CMAKE_PREFIX_PATH": "/opt/sdk-v1",
                    "PKG_CONFIG_PATH": "/opt/sdk-v1/lib/pkgconfig",
                },
            ),
            patch.object(builder, "ROOT", self.root),
            patch.object(builder, "load_profile", return_value=self.target),
            patch.object(builder, "load_source", return_value=self.source_spec),
            patch.object(builder, "load_build_config", return_value=self.config),
            patch.object(
                builder, "load_exported_symbols", return_value=self.exported_symbols
            ),
            patch.object(builder, "available_cpu_count", return_value=12),
            patch.object(
                builder,
                "require_executable",
                side_effect=lambda name: f"/usr/bin/{name}",
            ),
            patch.object(
                builder,
                "fetch_source",
                return_value=self.source_dir,
            ),
            patch.object(builder, "read_source_version", return_value="3.4.22"),
            patch.object(builder, "capture_cmd", side_effect=fake_capture),
            patch.object(builder, "run_cmd", side_effect=fake_run),
            patch.object(
                builder,
                "_check_build_config_header",
                side_effect=fake_check_header,
            ),
            patch.object(
                builder,
                "package_target",
                return_value=(self.root / "dist/libsdl3.zip", {"ok": True}),
            ),
        ):
            receipt = builder.build_target()

        self.assertEqual(receipt["artifact"], "dist/libsdl3.zip")
        self.assertEqual(receipt["artifactId"], self.source_spec.artifact_id)
        self.assertFalse(receipt["metrics"]["configureSkipped"])
        self.assertEqual(receipt["metrics"]["exportedSymbolCount"], 2)
        self.assertEqual(receipt["metrics"]["uncompressedBytes"], 3)
        configure = next(
            cmd for cmd in captured_commands if cmd[0] == "cmake" and "-S" in cmd
        )
        staged_src = Path(configure[configure.index("-S") + 1])
        self.assertNotEqual(staged_src, self.source_dir)
        self.assertIn(
            "#define SDL_DYNAMIC_API 0",
            (staged_src / "src/dynapi/SDL_dynapi.h").read_text(encoding="utf-8"),
        )
        self.assertIn(
            "#define SDL_DYNAMIC_API 1",
            (self.source_dir / "src/dynapi/SDL_dynapi.h").read_text(encoding="utf-8"),
        )
        self.assertIn(
            "SDL_Init;",
            (staged_src / "src/dynapi/SDL_dynapi.sym").read_text(encoding="utf-8"),
        )
        self.assertIn(
            "SDL_Everything;",
            (self.source_dir / "src/dynapi/SDL_dynapi.sym").read_text(encoding="utf-8"),
        )
        self.assertIn("-DSDL_CCACHE=ON", configure)
        self.assertIn("-DCMAKE_C_COMPILER_LAUNCHER=/usr/bin/ccache", configure)
        self.assertIn("-DSDL_REVISION=SDL-3.4.22-aaaaaaa", configure)
        self.assertIn("-DCMAKE_AR=/usr/bin/llvm-ar", configure)
        self.assertIn("-DCMAKE_RANLIB=/usr/bin/llvm-ranlib", configure)
        self.assertIn("-DCMAKE_NM=/usr/bin/llvm-nm", configure)
        self.assertIn("-DCMAKE_C_COMPILER_AR=/usr/bin/llvm-ar", configure)
        self.assertIn("-DCMAKE_C_COMPILER_RANLIB=/usr/bin/llvm-ranlib", configure)
        self.assertIn("-DCMAKE_C_FLAGS_MINSIZEREL=", configure)
        self.assertIn("-DCMAKE_INTERPROCEDURAL_OPTIMIZATION=OFF", configure)

        c_flags_arg = next(
            arg for arg in configure if isinstance(arg, str) and arg.startswith("-DCMAKE_C_FLAGS=")
        )
        c_tokens = shlex.split(c_flags_arg.removeprefix("-DCMAKE_C_FLAGS="))
        self.assertIn("-Oz", c_tokens)
        self.assertIn("-fno-ident", c_tokens)
        self.assertIn("-march=x86-64-v2", c_tokens)
        self.assertIn("-flto=full", c_tokens)
        self.assertIn(f"-ffile-prefix-map={staged_src}=sdl-src", c_tokens)
        self.assertIn(f"-ffile-prefix-map={self.root}=.", c_tokens)

        ld_flags_arg = next(
            arg
            for arg in configure
            if isinstance(arg, str) and arg.startswith("-DCMAKE_SHARED_LINKER_FLAGS=")
        )
        ld_tokens = shlex.split(ld_flags_arg.removeprefix("-DCMAKE_SHARED_LINKER_FLAGS="))
        self.assertIn("-fuse-ld=lld", ld_tokens)
        self.assertIn("-flto=full", ld_tokens)
        self.assertIn("-Wl,-z,pack-relative-relocs", ld_tokens)
        self.assertIn("-Wl,--threads=12", ld_tokens)
        self.assertIn("-Wl,--lto-partitions=12", ld_tokens)
        self.assertFalse(any("{jobs}" in tok for tok in ld_tokens))

        self.assertEqual(
            checked_headers[0].parts[-3:],
            ("include-config-minsizerel", "build_config", "SDL_build_config.h"),
        )
        self.assertFalse(stale_dir.exists())

    def test_build_target_keeps_stale_dirs_when_package_fails_and_uses_dynamic_build_type_header(
        self,
    ) -> None:
        self.config["buildType"] = "Release"
        target_build_dir = self.root / "build/linux-x64"
        stale_dir = target_build_dir / "deadbeef00000000"
        stale_dir.mkdir(parents=True)
        checked_headers: list[Path] = []

        def fake_capture(cmd, *, cwd=None, env=None):
            if cmd[:2] == ["clang", "--version"]:
                return "Ubuntu clang version 21.1.8\n"
            raise AssertionError(f"Unexpected capture command: {cmd}")

        def fake_run(cmd, *, cwd=None, env=None):
            if cmd[0] == "cmake" and "--install" in cmd:
                destdir = Path(env["DESTDIR"])
                lib = destdir / "usr/local/lib/libSDL3.so.0"
                lib.parent.mkdir(parents=True, exist_ok=True)
                lib.write_bytes(b"elf")

        with (
            patch.dict(os.environ, {"LIBSDL3_BUILD_CONTAINER": "1"}),
            patch.object(builder, "ROOT", self.root),
            patch.object(builder, "load_profile", return_value=self.target),
            patch.object(builder, "load_source", return_value=self.source_spec),
            patch.object(builder, "load_build_config", return_value=self.config),
            patch.object(
                builder, "load_exported_symbols", return_value=self.exported_symbols
            ),
            patch.object(builder, "available_cpu_count", return_value=4),
            patch.object(builder, "require_executable", side_effect=lambda name: name),
            patch.object(builder, "fetch_source", return_value=self.source_dir),
            patch.object(builder, "read_source_version", return_value="3.4.22"),
            patch.object(builder, "capture_cmd", side_effect=fake_capture),
            patch.object(builder, "run_cmd", side_effect=fake_run),
            patch.object(
                builder,
                "_check_build_config_header",
                side_effect=lambda path, target: checked_headers.append(path) or {},
            ),
            patch.object(
                builder,
                "package_target",
                side_effect=RuntimeError("verify failed"),
            ),
            self.assertRaisesRegex(RuntimeError, "verify failed"),
        ):
            builder.build_target()

        self.assertEqual(
            checked_headers[0].parts[-3:],
            ("include-config-release", "build_config", "SDL_build_config.h"),
        )
        self.assertTrue(stale_dir.exists())

    def test_windows_build_uses_sdl_declspec_and_def_only_on_shared_linker(self) -> None:
        windows_target = TargetProfile(
            name="windows-x64",
            system="windows",
            cpu="x86_64",
            library="SDL3.dll",
            library_dir="bin",
            glibc_max=None,
        )
        captured_commands: list[list[str | Path]] = []

        def fake_run(cmd, *, cwd=None, env=None):
            captured_commands.append(list(cmd))
            if cmd[0] == "cmake" and "--install" in cmd:
                destdir = Path(env["DESTDIR"])
                lib = destdir / "usr/local/bin/SDL3.dll"
                lib.parent.mkdir(parents=True, exist_ok=True)
                lib.write_bytes(b"pe")

        with (
            patch.dict(os.environ, {"LIBSDL3_BUILD_CONTAINER": "1"}),
            patch.object(builder, "ROOT", self.root),
            patch.object(builder, "load_profile", return_value=windows_target),
            patch.object(builder, "load_source", return_value=self.source_spec),
            patch.object(builder, "load_build_config", return_value=self.config),
            patch.object(
                builder, "load_exported_symbols", return_value=self.exported_symbols
            ),
            patch.object(builder, "available_cpu_count", return_value=8),
            patch.object(builder, "require_executable", side_effect=lambda name: name),
            patch.object(builder, "fetch_source", return_value=self.source_dir),
            patch.object(builder, "read_source_version", return_value="3.4.22"),
            patch.object(builder, "capture_cmd", return_value="Ubuntu clang version 21.1.8\n"),
            patch.object(builder, "run_cmd", side_effect=fake_run),
            patch.object(builder, "_check_build_config_header", return_value={}),
            patch.object(
                builder,
                "package_target",
                return_value=(self.root / "dist/libsdl3-win.zip", {"ok": True}),
            ),
        ):
            receipt = builder.build_target(target_name="windows-x64")

        self.assertEqual(receipt["metrics"]["exportedSymbolCount"], 2)
        configure = next(
            cmd for cmd in captured_commands if cmd[0] == "cmake" and "-S" in cmd
        )
        self.assertIn("-DCMAKE_C_COMPILER_LAUNCHER=ccache", configure)
        self.assertIn("-DCMAKE_CXX_COMPILER_LAUNCHER=ccache", configure)
        self.assertIn("-DSDL_REVISION=SDL-3.4.22-aaaaaaa", configure)
        c_flags_arg = next(
            arg for arg in configure if isinstance(arg, str) and arg.startswith("-DCMAKE_C_FLAGS=")
        )
        cxx_flags_arg = next(
            arg for arg in configure if isinstance(arg, str) and arg.startswith("-DCMAKE_CXX_FLAGS=")
        )
        exe_ld_arg = next(
            arg for arg in configure if isinstance(arg, str) and arg.startswith("-DCMAKE_EXE_LINKER_FLAGS=")
        )
        shared_ld_arg = next(
            arg for arg in configure if isinstance(arg, str) and arg.startswith("-DCMAKE_SHARED_LINKER_FLAGS=")
        )
        self.assertIn("-DSDL_DECLSPEC=", shlex.split(c_flags_arg.removeprefix("-DCMAKE_C_FLAGS=")))
        self.assertIn("-DSDL_DECLSPEC=", shlex.split(cxx_flags_arg.removeprefix("-DCMAKE_CXX_FLAGS=")))
        self.assertFalse(
            any(tok.startswith("-Wl,--Xlink=/def:") for tok in shlex.split(exe_ld_arg.removeprefix("-DCMAKE_EXE_LINKER_FLAGS=")))
        )
        def_flags = [
            tok for tok in shlex.split(shared_ld_arg.removeprefix("-DCMAKE_SHARED_LINKER_FLAGS="))
            if tok.startswith("-Wl,--Xlink=/def:")
        ]
        self.assertEqual(len(def_flags), 1)
        def_path = Path(def_flags[0].removeprefix("-Wl,--Xlink=/def:"))
        self.assertEqual(
            def_path.read_text(encoding="utf-8"),
            "LIBRARY SDL3.dll\nEXPORTS\n    SDL_Init\n    SDL_Quit\n",
        )

    def test_configure_cache_is_reused_until_source_checkout_is_replaced(self) -> None:
        captured_commands: list[list[str | Path]] = []
        previous_object = self.root / "unused"
        ccache_path = {"value": "ccache"}

        def fake_run(cmd, *, cwd=None, env=None):
            captured_commands.append(list(cmd))
            if cmd[0] == "cmake" and "-B" in cmd:
                build_dir = Path(cmd[cmd.index("-B") + 1])
                self.assertFalse(previous_object.exists())
                build_dir.mkdir(parents=True, exist_ok=True)
                (build_dir / "build.ninja").write_text("# ninja\n", encoding="utf-8")
                (build_dir / "CMakeCache.txt").write_text("# cache\n", encoding="utf-8")
            elif cmd[0] == "cmake" and "--install" in cmd:
                destdir = Path(env["DESTDIR"])
                lib = destdir / "usr/local/lib/libSDL3.so.0"
                lib.parent.mkdir(parents=True, exist_ok=True)
                lib.write_bytes(b"elf")

        with (
            patch.dict(os.environ, {"LIBSDL3_BUILD_CONTAINER": "1"}),
            patch.object(builder, "ROOT", self.root),
            patch.object(builder, "load_profile", return_value=self.target),
            patch.object(builder, "load_source", return_value=self.source_spec),
            patch.object(builder, "load_build_config", return_value=self.config),
            patch.object(
                builder, "load_exported_symbols", return_value=self.exported_symbols
            ),
            patch.object(builder, "available_cpu_count", return_value=8),
            patch.object(
                builder,
                "require_executable",
                side_effect=lambda name: ccache_path["value"] if name == "ccache" else name,
            ),
            patch.object(builder, "fetch_source", return_value=self.source_dir),
            patch.object(builder, "read_source_version", return_value="3.4.22"),
            patch.object(builder, "capture_cmd", return_value="Ubuntu clang version 21.1.8\n"),
            patch.object(builder, "run_cmd", side_effect=fake_run),
            patch.object(builder, "_check_build_config_header", return_value={}),
            patch.object(
                builder,
                "package_target",
                return_value=(self.root / "dist/libsdl3.zip", {"ok": True}),
            ),
        ):
            first = builder.build_target()
            second = builder.build_target()
            configure = next(cmd for cmd in captured_commands if "-B" in cmd)
            previous_object = Path(configure[configure.index("-B") + 1]) / "stale.o"
            previous_object.touch()
            os.environ["HOSTNAME"] = "ephemeral-container-name"
            changed_host_metadata = builder.build_target()
            os.environ["CMAKE_PREFIX_PATH"] = "/opt/sdk-v2"
            os.environ["PKG_CONFIG_PATH"] = "/opt/sdk-v2/lib/pkgconfig"
            changed_configure_environment = builder.build_target()
            ccache_path["value"] = "/opt/bin/ccache"
            changed_configure = builder.build_target()
            old_source = self.source_dir.with_name("old-source")
            self.source_dir.rename(old_source)
            shutil.copytree(old_source, self.source_dir)
            repaired = builder.build_target()

        self.assertFalse(first["metrics"]["configureSkipped"])
        self.assertTrue(second["metrics"]["configureSkipped"])
        self.assertTrue(changed_host_metadata["metrics"]["configureSkipped"])
        self.assertFalse(changed_configure_environment["metrics"]["configureSkipped"])
        self.assertFalse(changed_configure["metrics"]["configureSkipped"])
        self.assertFalse(repaired["metrics"]["configureSkipped"])
        configure_calls = [cmd for cmd in captured_commands if cmd[0] == "cmake" and "-S" in cmd]
        self.assertEqual(len(configure_calls), 4)

    def test_build_identity_ignores_python_edits_and_tracks_symbols_and_config(self) -> None:
        with patch.object(builder, "ROOT", self.root):
            base = builder._build_identity(
                self.source_spec, "clang 21", self.target, self.config, self.exported_symbols
            )
            (self.root / "libsdl3_build/builder.py").write_text("# comment changed", encoding="utf-8")
            (self.root / "libsdl3_build/config.py").write_text("# comment changed", encoding="utf-8")
            after_python = builder._build_identity(
                self.source_spec, "clang 21", self.target, self.config, self.exported_symbols
            )
            after_symbols = builder._build_identity(
                self.source_spec, "clang 21", self.target, self.config, [*self.exported_symbols, "SDL_GetError"]
            )
            changed_config = dict(self.config, march="x86-64-v3")
            after_config = builder._build_identity(
                self.source_spec, "clang 21", self.target, changed_config, self.exported_symbols
            )

        self.assertEqual(base, after_python)
        self.assertNotEqual(base, after_symbols)
        self.assertNotEqual(base, after_config)

    def test_prune_removes_only_stale_identity_directories(self) -> None:
        target_build_dir = self.root / "build/linux-x64"
        target_build_dir.mkdir(parents=True)
        keep_dir = target_build_dir / ("a" * 16)
        keep_dir.mkdir()
        stale_dir = target_build_dir / ("b" * 16)
        stale_dir.mkdir()
        (stale_dir / "cached-object").write_bytes(b"old")
        notes_dir = target_build_dir / "investigation"
        notes_dir.mkdir()
        (notes_dir / "notes.txt").write_text("keep", encoding="utf-8")
        notes_file = target_build_dir / "notes.txt"
        notes_file.write_text("keep", encoding="utf-8")
        identity_file = target_build_dir / ("c" * 16)
        identity_file.write_text("keep", encoding="utf-8")
        lock_file = target_build_dir / ".lock"
        lock_file.touch()

        builder._prune_stale_build_dirs(target_build_dir, keep_dir.name)

        self.assertFalse(stale_dir.exists())
        for preserved in (keep_dir, notes_dir, notes_file, identity_file, lock_file):
            with self.subTest(path=preserved):
                self.assertTrue(preserved.exists())

    def test_container_image_reuses_latest_timestamp_tag(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "Dockerfile").write_text("FROM ubuntu:26.04\n")
            listed = "libsdl3-build:local-202612020100\nlibsdl3-build:local-202612031730\n"
            with (
                patch.object(builder, "require_executable"),
                patch.object(builder, "capture_cmd", return_value=listed),
                patch.object(builder, "run_cmd") as run,
            ):
                self.assertEqual(
                    build_container_image(root=root),
                    "libsdl3-build:local-202612031730",
                )
            run.assert_not_called()

    def test_container_image_builds_only_when_matching_label_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dockerfile = root / "Dockerfile"
            original = "FROM ubuntu:26.04\n"
            dockerfile.write_text(original)
            images: dict[str, str] = {}

            def query(command, **kwargs):
                self.assertEqual(command[:3], ["docker", "image", "ls"])
                label = command[command.index("--filter") + 1]
                identity = label.removeprefix("label=org.libsdl3-build.identity=")
                return "\n".join(
                    image for image, value in images.items() if value == identity
                )

            def build(command, **kwargs):
                self.assertEqual(command[:2], ["docker", "build"])
                label = command[command.index("--label") + 1]
                image = command[command.index("-t") + 1]
                images[image] = label.removeprefix("org.libsdl3-build.identity=")

            with (
                patch.object(builder, "require_executable"),
                patch.object(builder, "datetime") as clock,
                patch.object(builder, "capture_cmd", side_effect=query),
                patch.object(builder, "run_cmd", side_effect=build) as run,
            ):
                for minute, contents, expected_minute, builds in (
                    (19, original, 19, 1),
                    (21, original, 19, 1),
                    (23, original + "RUN echo changed\n", 23, 2),
                    (30, original, 19, 2),
                ):
                    with self.subTest(minute=minute):
                        clock.now.return_value.astimezone.return_value = datetime(
                            2026, 12, 3, 17, minute
                        )
                        dockerfile.write_text(contents)
                        self.assertEqual(
                            build_container_image(root=root),
                            f"libsdl3-build:local-2026120317{expected_minute:02d}",
                        )
                        self.assertEqual(run.call_count, builds)
                self.assertEqual(len(images), 2)

    def test_container_image_query_failure_does_not_build(self) -> None:
        failure = subprocess.CalledProcessError(1, ["docker"])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "Dockerfile").write_text("FROM ubuntu:26.04\n")
            with (
                patch.object(builder, "require_executable"),
                patch.object(builder, "capture_cmd", side_effect=failure),
                patch.object(builder, "run_cmd") as run,
                self.assertRaisesRegex(RuntimeError, "Could not query local container images"),
            ):
                build_container_image(root=root)
            run.assert_not_called()

    def test_run_container_command_and_run_in_container_forward_args(self) -> None:
        commit = "a" * 40
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            with (
                patch.object(builder, "build_container_image", return_value="libsdl3-build:test"),
                patch.object(builder, "run_cmd") as run,
            ):
                run_container_command(["verify", "--path", "dist/sdl.zip"], root=root)
                run_in_container(sdl_commit=commit, root=root)
            first_cmd = run.call_args_list[0].args[0]
            self.assertEqual(first_cmd[:3], ["docker", "run", "--rm"])
            self.assertIn(f"{root}:/workspace", first_cmd)
            self.assertEqual(
                first_cmd[first_cmd.index("libsdl3-build:test") + 1 :],
                ["verify", "--path", "dist/sdl.zip"],
            )
            second_cmd = run.call_args_list[1].args[0]
            self.assertEqual(
                second_cmd[second_cmd.index("libsdl3-build:test") + 1 :],
                ["build", "--target", "linux-x64", "--sdl-commit", commit],
            )


if __name__ == "__main__":
    unittest.main()
