from __future__ import annotations

import copy
import os
import shlex
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from libsdl3_build import builder
from libsdl3_build.builder import (
    build_container_image,
    container_image_identity,
    run_container_command,
    run_in_container,
)
from libsdl3_build.config import SdlSource, TargetProfile, load_build_config


class BuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for rel in (
            "build-config.json",
            "Dockerfile",
            "targets.json",
            "libsdl3_build/builder.py",
            "libsdl3_build/config.py",
        ):
            target = self.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(rel, encoding="utf-8")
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
            glibc_max=(2, 43),
        )
        self.config = copy.deepcopy(load_build_config())

    def test_build_target_configures_explicit_full_lto_clears_minsizerel_override_and_prunes_stale_dirs(
        self,
    ) -> None:
        target_build_dir = self.root / "build/linux-x64"
        stale_dir = target_build_dir / "deadbeef00000000"
        stale_dir.mkdir(parents=True)
        (stale_dir / "old.txt").write_text("stale", encoding="utf-8")
        lock_file = target_build_dir / ".lock"
        lock_file.write_text("", encoding="utf-8")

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

        def fake_check_header(path: Path) -> dict:
            checked_headers.append(path)
            return {"vulkan": True}

        with (
            patch.dict(os.environ, {"LIBSDL3_BUILD_CONTAINER": "1"}),
            patch.object(builder, "ROOT", self.root),
            patch.object(builder, "load_profile", return_value=self.target),
            patch.object(builder, "load_source", return_value=self.source_spec),
            patch.object(builder, "load_build_config", return_value=self.config),
            patch.object(builder, "available_cpu_count", return_value=12),
            patch.object(
                builder,
                "require_executable",
                side_effect=lambda name: f"/usr/bin/{name}",
            ),
            patch.object(
                builder,
                "fetch_source",
                return_value=self.root / "src/SDL",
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
        configure = captured_commands[0]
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
        self.assertIn(f"-ffile-prefix-map={self.root}=.", c_tokens)
        self.assertNotIn("-Os", c_tokens)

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
        self.assertTrue(lock_file.exists())
        remaining_dirs = [p for p in target_build_dir.iterdir() if p.is_dir()]
        self.assertEqual(len(remaining_dirs), 1)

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
            patch.object(builder, "available_cpu_count", return_value=4),
            patch.object(builder, "require_executable", side_effect=lambda name: name),
            patch.object(builder, "fetch_source", return_value=self.root / "src/SDL"),
            patch.object(builder, "read_source_version", return_value="3.4.22"),
            patch.object(builder, "capture_cmd", side_effect=fake_capture),
            patch.object(builder, "run_cmd", side_effect=fake_run),
            patch.object(
                builder,
                "_check_build_config_header",
                side_effect=lambda path: checked_headers.append(path) or {},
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

    def test_container_image_identity_tracks_dockerfile_content(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dockerfile = root / "Dockerfile"
            dockerfile.write_text("FROM ubuntu:26.04\n")
            fixed_identity, fixed_image = container_image_identity(
                root, now=datetime(2026, 12, 3, 17, 30)
            )
            self.assertEqual(fixed_image, "libsdl3-build:local-202612031730")
            base_identity, base_image = container_image_identity(root)
            self.assertEqual(base_identity, fixed_identity)
            self.assertRegex(base_image, r"^libsdl3-build:local-\d{12}$")

            dockerfile.write_text("FROM ubuntu:26.04\nRUN echo changed\n")
            changed_identity, _ = container_image_identity(root)
            self.assertNotEqual(changed_identity, base_identity)

    def test_container_image_reuses_latest_timestamp_tag(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "Dockerfile").write_text("FROM ubuntu:26.04\n")
            identity, _ = container_image_identity(root)
            listed = "libsdl3-build:local-202612020100\nlibsdl3-build:local-202612031730\n"
            with (
                patch.object(builder, "require_executable"),
                patch.object(builder, "capture_cmd", return_value=listed) as capture,
                patch.object(builder, "run_cmd") as run,
            ):
                self.assertEqual(
                    build_container_image(root=root),
                    "libsdl3-build:local-202612031730",
                )
            capture.assert_called_once_with(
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
                ["build", "--sdl-commit", commit],
            )


if __name__ == "__main__":
    unittest.main()
