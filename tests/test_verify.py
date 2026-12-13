from __future__ import annotations

import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from libsdl3_build import verify


class VerifyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_load_smoke_checks_registered_drivers_and_always_quits(self):
        cases = (
            ((b"wayland", b"x11"), (b"vulkan", b"software"), None),
            ((b"wayland", b"x11"), (b"software",), "Vulkan renderer is not registered"),
            ((b"x11",), (b"vulkan",), "X11 and Wayland"),
            ((b"wayland",), (b"vulkan",), "X11 and Wayland"),
        )
        for video, renderers, error in cases:
            runtime = Mock()
            runtime.SDL_GetVersion.return_value = 3004022
            runtime.SDL_Init.return_value = True
            runtime.SDL_GetNumVideoDrivers.return_value = len(video)
            runtime.SDL_GetVideoDriver.side_effect = video
            runtime.SDL_GetNumRenderDrivers.return_value = len(renderers)
            runtime.SDL_GetRenderDriver.side_effect = renderers
            with self.subTest(video=video, renderers=renderers), patch.object(verify.ctypes, "CDLL", return_value=runtime):
                if error is None:
                    self.assertEqual(verify._smoke_load(self.root / "libSDL3.so.0"), "3.4.22")
                else:
                    with self.assertRaisesRegex(RuntimeError, error):
                        verify._smoke_load(self.root / "libSDL3.so.0")
                runtime.SDL_Quit.assert_called_once_with()

    def test_verify_rejects_extra_files_in_zip(self):
        archive_path = self.root / "extra.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("libSDL3.so.0", b"elf")
            archive.writestr("LICENSE.txt", b"license")
        with self.assertRaisesRegex(RuntimeError, "must contain only libSDL3.so.0"):
            verify.verify_path(archive_path)

    def test_library_verification_counts_only_defined_function_api_exports(self):
        required = sorted(verify.REQUIRED_SYMBOLS)
        symbol_lines = [
            f"  {index}: 0000000000001000    16 FUNC GLOBAL DEFAULT  12 {name}@@SDL3_0"
            for index, name in enumerate(required, start=1)
            if name != "SDL_Init"
        ]
        invalid_symbols = (
            "  99: 0000000000000000     0 NOTYPE GLOBAL DEFAULT UND SDL_Init",
            "  99: 0000000000000000     0 FUNC GLOBAL DEFAULT ABS SDL_Init",
            "  99: 0000000000001000     4 OBJECT GLOBAL DEFAULT  12 SDL_Init",
        )
        for invalid_symbol in invalid_symbols:
            with self.subTest(symbol=invalid_symbol):
                outputs = iter(
                    (
                        "Class: ELF64\nMachine: Advanced Micro Devices X86-64\nType: DYN (Shared object file)",
                        "(SONAME) Library soname: [libSDL3.so.0]\n(NEEDED) Shared library: [libc.so.6]",
                        "Version needs section\n  Name: GLIBC_2.35",
                        "\n".join([*symbol_lines, invalid_symbol]),
                    )
                )

                with (
                    patch.object(verify, "require_executable", return_value="readelf"),
                    patch.object(verify, "_readelf", side_effect=outputs),
                    self.assertRaisesRegex(RuntimeError, "missing required public APIs.*SDL_Init"),
                ):
                    verify._check_library(self.root / "libSDL3.so.0")

    def test_verify_preserves_caller_directories_with_temporary_looking_names(self):
        for direct_file in (False, True):
            for fails in (False, True):
                with self.subTest(direct_file=direct_file, fails=fails):
                    supplied = self.root / f"libsdl3-verify-owned-{direct_file}-{fails}"
                    supplied.mkdir()
                    library = supplied / "libSDL3.so.0"
                    library.write_bytes(b"elf")
                    notes = supplied / "notes.txt"
                    notes.write_text("keep", encoding="utf-8")
                    with (
                        patch.object(
                            verify,
                            "_check_library",
                            side_effect=RuntimeError("invalid ELF") if fails else None,
                            return_value={},
                        ),
                        patch.object(verify, "_smoke_load"),
                    ):
                        if fails:
                            with self.assertRaisesRegex(RuntimeError, "invalid ELF"):
                                verify.verify_path(library if direct_file else supplied)
                        else:
                            verify.verify_path(library if direct_file else supplied)
                    self.assertEqual(library.read_bytes(), b"elf")
                    self.assertEqual(notes.read_text(encoding="utf-8"), "keep")

    def test_verify_removes_only_its_extracted_zip_directory(self):
        archive_path = self.root / "runtime.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("libSDL3.so.0", b"elf")
        for fails in (False, True):
            extracted = []

            def check_library(library, *, extracted=extracted, fails=fails):
                extracted.append(library)
                self.assertEqual(library.read_bytes(), b"elf")
                if fails:
                    raise RuntimeError("invalid ELF")
                return {}

            with (
                self.subTest(fails=fails),
                patch.object(verify, "_check_library", side_effect=check_library),
                patch.object(verify, "_smoke_load"),
            ):
                if fails:
                    with self.assertRaisesRegex(RuntimeError, "invalid ELF"):
                        verify.verify_path(archive_path)
                else:
                    verify.verify_path(archive_path)
            self.assertFalse(extracted[0].parent.exists())
            self.assertTrue(archive_path.is_file())

    def test_verify_rejects_nested_library_path_in_zip(self):
        archive_path = self.root / "nested.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("lib/libSDL3.so.0", b"elf")
        with self.assertRaisesRegex(RuntimeError, "must contain only libSDL3.so.0"):
            verify.verify_path(archive_path)

    def test_verify_rejects_symlink_entry_in_zip(self):
        archive_path = self.root / "symlink.zip"
        info = zipfile.ZipInfo("libSDL3.so.0")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr(info, b"libSDL3.so.0.8.9")
        with self.assertRaisesRegex(RuntimeError, "cannot be a symlink"):
            verify.verify_path(archive_path)

    def test_verify_rejects_empty_zip_or_missing_library(self):
        empty_zip = self.root / "empty.zip"
        with zipfile.ZipFile(empty_zip, "w"):
            pass
        with self.assertRaisesRegex(RuntimeError, "must contain only libSDL3.so.0"):
            verify.verify_path(empty_zip)

        missing_zip = self.root / "other.zip"
        with zipfile.ZipFile(missing_zip, "w") as archive:
            archive.writestr("README.txt", b"not sdl")
        with self.assertRaisesRegex(RuntimeError, "must contain only libSDL3.so.0"):
            verify.verify_path(missing_zip)


if __name__ == "__main__":
    unittest.main()
