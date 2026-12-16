from __future__ import annotations

import hashlib
import json
import stat
import tempfile
import unittest
import zipfile
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from libsdl3_build import package
from libsdl3_build.config import SdlSource, load_profile


class PackageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "build").mkdir()
        self.locked = SdlSource(
            repository="https://github.com/libsdl-org/SDL.git",
            tag="release-3.8.9",
            version="3.8.9",
            commit="a" * 40,
            date="2025-01-02T03:04:05+00:00",
        )
        self.prefix = self.root / "prefix"
        library_target = self.prefix / "lib" / "libSDL3.so.0.8.9"
        library_target.parent.mkdir(parents=True, exist_ok=True)
        library_target.write_text("SDL runtime fixture", encoding="utf-8")
        (self.prefix / "lib" / "libSDL3.so.0").symlink_to("libSDL3.so.0.8.9")

    def test_override_package_keeps_release_artifact_and_dependency_lock(self):
        override = replace(self.locked, tag=None, version="3.11.7", commit="b" * 40)
        dependency = self.root / "dependencies.json"
        dependency.write_text(json.dumps({"sdl": asdict(self.locked)}), encoding="utf-8")
        original_lock = dependency.read_bytes()
        reports = [{"version": spec.version} for spec in (self.locked, override)]
        pending = iter(reports)

        def verify_temporary_archive(path, target):
            self.assertEqual(target.name, "linux-x64")
            self.assertTrue(path.is_file())
            self.assertEqual(path.suffix, ".zip")
            self.assertTrue(path.is_relative_to(self.root / "build"))
            with zipfile.ZipFile(path) as archive:
                self.assertEqual(archive.namelist(), ["libSDL3.so.0"])
            return next(pending)

        with (
            patch.object(package, "ROOT", self.root),
            patch.object(package, "verify_path", side_effect=verify_temporary_archive) as verify_mock,
        ):
            release, release_report = package.package_target(self.prefix, self.locked)
            release_bytes = release.read_bytes()
            artifact, override_report = package.package_target(self.prefix, override)

        self.assertEqual(verify_mock.call_count, 2)
        self.assertEqual([release_report, override_report], reports)
        self.assertEqual(release.name, "libsdl3-3.8.9-r1-linux-x64.zip")
        self.assertEqual(artifact.name, f"libsdl3-3.11.7-{override.commit[:12]}-linux-x64.zip")
        self.assertEqual(release.read_bytes(), release_bytes)
        self.assertEqual(dependency.read_bytes(), original_lock)
        with zipfile.ZipFile(artifact) as archive:
            self.assertEqual(archive.namelist(), ["libSDL3.so.0"])
            info = archive.getinfo("libSDL3.so.0")
            self.assertEqual((info.external_attr >> 16) & 0o170000, stat.S_IFREG)
            self.assertEqual(archive.read("libSDL3.so.0"), b"SDL runtime fixture")
        checksums = (self.root / "dist/SHA256SUMS").read_text(encoding="utf-8")
        for path in (release, artifact):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertIn(f"{digest}  {path.name}\n", checksums)
        self.assertEqual(list((self.root / "build").iterdir()), [])

    def test_two_targets_share_snapshot_and_keep_both_checksums_on_rebuild(self):
        linux, windows = load_profile("linux-x64"), load_profile("windows-x64")
        dll = self.prefix / "bin" / "SDL3.dll"
        dll.parent.mkdir()
        dll.write_bytes(b"Windows DLL")
        with (
            patch.object(package, "ROOT", self.root),
            patch.object(package, "verify_path", return_value={"version": self.locked.version}) as verify,
        ):
            linux_zip, _ = package.package_target(self.prefix, self.locked, linux)
            windows_zip, _ = package.package_target(self.prefix, self.locked, windows)
            self.assertEqual(verify.call_args.args[1], windows)
            self.assertEqual(windows_zip.name, "libsdl3-3.8.9-r1-windows-x64.zip")
            with zipfile.ZipFile(windows_zip) as archive:
                self.assertEqual(archive.namelist(), ["SDL3.dll"])
                self.assertEqual(archive.read("SDL3.dll"), dll.read_bytes())
            package.package_target(self.prefix, self.locked, linux)
            self.assertEqual(verify.call_args.args[1], linux)
        expected = "".join(
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
            for path in (linux_zip, windows_zip)
        )
        self.assertEqual((self.root / "dist/SHA256SUMS").read_text(), expected)

    def test_mismatched_library_version_is_rejected_before_promotion(self):
        with (
            patch.object(package, "ROOT", self.root),
            patch.object(package, "verify_path", return_value={"version": "3.8.8"}),
            self.assertRaisesRegex(RuntimeError, "3.8.8 does not match 3.8.9"),
        ):
            package.package_target(self.prefix, self.locked)
        self.assertEqual(list((self.root / "dist").iterdir()), [])
        self.assertEqual(list((self.root / "build").iterdir()), [])

    def test_verification_failure_keeps_published_artifact_and_checksums(self):
        with (
            patch.object(package, "ROOT", self.root),
            patch.object(package, "verify_path", return_value={"version": self.locked.version}),
        ):
            artifact, _ = package.package_target(self.prefix, self.locked)
        original_artifact = artifact.read_bytes()
        checksums = self.root / "dist/SHA256SUMS"
        original_checksums = checksums.read_bytes()
        (self.prefix / "lib/libSDL3.so.0.8.9").write_bytes(b"new unverified library")

        def reject_archive(path, target):
            self.assertEqual(target.name, "linux-x64")
            self.assertTrue(path.is_file())
            self.assertEqual(path.suffix, ".zip")
            self.assertTrue(path.is_relative_to(self.root / "build"))
            self.assertEqual(artifact.read_bytes(), original_artifact)
            raise RuntimeError("Fixture verification failure")

        with (
            patch.object(package, "ROOT", self.root),
            patch.object(package, "verify_path", side_effect=reject_archive),
            self.assertRaisesRegex(RuntimeError, "Fixture verification failure"),
        ):
            package.package_target(self.prefix, self.locked)

        self.assertEqual(artifact.read_bytes(), original_artifact)
        self.assertEqual(checksums.read_bytes(), original_checksums)
        self.assertEqual(list((self.root / "build").iterdir()), [])
        self.assertEqual(
            sorted(path.name for path in (self.root / "dist").iterdir()),
            [".lock", "SHA256SUMS", artifact.name],
        )

    def test_checksum_promotion_failure_restores_previous_delivery(self):
        with (
            patch.object(package, "ROOT", self.root),
            patch.object(package, "verify_path", return_value={"version": self.locked.version}),
        ):
            artifact, _ = package.package_target(self.prefix, self.locked)
        original_artifact = artifact.read_bytes()
        checksums = self.root / "dist/SHA256SUMS"
        original_checksums = checksums.read_bytes()
        (self.prefix / "lib/libSDL3.so.0.8.9").write_bytes(b"new verified library")
        replace_path = Path.replace

        def reject_checksum_promotion(path, destination):
            if path.parent.name == "incoming" and path.name == "SHA256SUMS":
                raise OSError("Fixture checksum promotion failure")
            return replace_path(path, destination)

        for spec in (self.locked, replace(self.locked, tag=None, commit="b" * 40)):
            with (
                self.subTest(tag=spec.tag),
                patch.object(package, "ROOT", self.root),
                patch.object(package, "verify_path", return_value={"version": spec.version}),
                patch.object(Path, "replace", reject_checksum_promotion),
                self.assertRaisesRegex(OSError, "Fixture checksum promotion failure"),
            ):
                package.package_target(self.prefix, spec)
            self.assertEqual(artifact.read_bytes(), original_artifact)
            self.assertEqual(checksums.read_bytes(), original_checksums)
            self.assertEqual(
                sorted(path.name for path in (self.root / "dist").iterdir()),
                [".lock", "SHA256SUMS", artifact.name],
            )
            self.assertEqual(list((self.root / "build").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
