from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from libsdl3_build import cli
from libsdl3_build.config import SdlSource, load_profile
from libsdl3_build.locks import file_lock, target_lock


class CliTests(unittest.TestCase):
    def setUp(self):
        self.current = SdlSource(
            repository="https://github.com/libsdl-org/SDL.git",
            tag="release-3.8.9",
            version="3.8.9",
            commit="a" * 40,
            date="2025-01-02T03:04:05+00:00",
        )
        self.snapshot = {
            "tag": "release-3.10.0",
            "version": "3.10.0",
            "commit": "b" * 40,
            "date": "2025-02-03T04:05:06+00:00",
        }

    def test_update_writes_latest_snapshot_with_explicit_write(self):
        output = io.StringIO()
        with (
            patch.object(cli, "resolve_snapshot", return_value=self.snapshot),
            patch.object(cli, "load_source", return_value=self.current),
            patch.object(cli, "write_snapshot") as write,
            redirect_stdout(output),
        ):
            self.assertEqual(cli.main(["update", "--write"]), 0)
        write.assert_called_once_with(self.snapshot)
        result = json.loads(output.getvalue())
        self.assertEqual(result["tag"], self.snapshot["tag"])
        self.assertEqual(result["version"], self.snapshot["version"])
        self.assertTrue(result["changed"])
        self.assertTrue(result["written"])

    def test_update_previews_latest_release_without_writing_by_default(self):
        output = io.StringIO()
        with (
            patch.object(cli, "resolve_snapshot", return_value=self.snapshot) as resolve,
            patch.object(cli, "load_source", return_value=self.current),
            patch.object(cli, "write_snapshot") as write,
            redirect_stdout(output),
        ):
            self.assertEqual(cli.main(["update"]), 0)
        resolve.assert_called_once_with()
        write.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertEqual(result["commit"], self.snapshot["commit"])
        self.assertFalse(result.get("written", False))

    def test_host_build_forwards_default_or_override_command_to_container(self):
        commit = "ABCDEF0123456789" * 2 + "ABCDEF01"
        for expected_commit in (None, commit):
            command = ["build"]
            if expected_commit is not None:
                command.extend(["--sdl-commit", expected_commit])
            with (
                self.subTest(command=command),
                patch.dict(os.environ, {"LIBSDL3_BUILD_CONTAINER": ""}),
                patch.object(cli.platform, "system", return_value="Linux"),
                patch.object(cli, "run_in_container") as container,
            ):
                self.assertEqual(cli.main(command), 0)
            container.assert_called_once_with(target_name="linux-x64", sdl_commit=expected_commit)

    def test_host_verify_maps_project_path_into_container(self):
        artifact = cli.ROOT / "dist" / "libsdl3.zip"
        with (
            patch.dict(os.environ, {"LIBSDL3_BUILD_CONTAINER": ""}),
            patch.object(cli, "run_container_command") as run,
            patch.object(cli, "verify_path") as verify,
        ):
            self.assertEqual(cli.main(["verify", "--path", str(artifact)]), 0)
        run.assert_called_once_with(["verify", "--target", "linux-x64", "--path", "dist/libsdl3.zip"])
        verify.assert_not_called()

    def test_container_build_passes_default_or_override_to_builder(self):
        receipt = {"artifact": "dist/override.zip", "verification": {}}
        for commit in (None, "d" * 40):
            with self.subTest(commit=commit):
                command = ["build"]
                if commit is not None:
                    command.extend(["--sdl-commit", commit])
                with (
                    patch.dict(os.environ, {"LIBSDL3_BUILD_CONTAINER": "1"}),
                    patch.object(cli.platform, "system", return_value="Linux"),
                    patch.object(cli, "build_target", return_value=receipt) as build,
                    redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(cli.main(command), 0)
                build.assert_called_once_with(target_name="linux-x64", sdl_commit=commit)

    def test_windows_build_and_verify_forward_target_and_override(self):
        args = ["--target", "windows-x64"]
        commit = "d" * 40
        build_args = ["build", *args, "--sdl-commit", commit]
        verify_args = ["verify", *args, "--path", "dist/windows.zip"]
        with (
            patch.dict(os.environ, {"LIBSDL3_BUILD_CONTAINER": ""}),
            patch.object(cli.platform, "system", return_value="Linux"),
            patch.object(cli, "run_in_container") as build,
            patch.object(cli, "run_container_command") as verify,
        ):
            self.assertEqual(cli.main(build_args), 0)
            self.assertEqual(cli.main(verify_args), 0)
        build.assert_called_once_with(target_name="windows-x64", sdl_commit=commit)
        verify.assert_called_once_with(verify_args)
        with (
            patch.dict(os.environ, {"LIBSDL3_BUILD_CONTAINER": "1"}),
            patch.object(cli.platform, "system", return_value="Linux"),
            patch.object(cli, "build_target", return_value={}) as build,
            patch.object(cli, "verify_path", return_value={}) as verify,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(cli.main(build_args), 0)
            self.assertEqual(cli.main(verify_args), 0)
        build.assert_called_once_with(target_name="windows-x64", sdl_commit=commit)
        verify.assert_called_once_with(cli.ROOT / "dist/windows.zip", load_profile("windows-x64"))


class LockSafetyTests(unittest.TestCase):
    def test_symlinked_lock_cannot_open_another_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            protected = root / "dependencies.json"
            protected.write_bytes(b"existing dependency snapshot")
            lock = root / "update.lock"
            lock.symlink_to(protected)
            with self.assertRaises(OSError), file_lock(lock):
                self.fail("Symbolic link was opened as a lock")
            self.assertEqual(protected.read_bytes(), b"existing dependency snapshot")

    def test_concurrent_target_build_reports_busy_and_can_be_retried(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                target_lock(root, "linux-x64"),
                self.assertRaisesRegex(RuntimeError, "Another process is building linux-x64"),
                target_lock(root, "linux-x64"),
            ):
                self.fail("A concurrent build acquired the target lock")
            with target_lock(root, "linux-x64"):
                pass


if __name__ == "__main__":
    unittest.main()
