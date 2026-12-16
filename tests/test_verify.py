from __future__ import annotations

import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from libsdl3_build import verify
from libsdl3_build.config import load_exported_symbols, load_profile


ELF_SECTIONS = (
    "  [12] .text    PROGBITS 0000000000001000 001000 000100 00 AX 0 0 16\n"
    "  [13] .data    PROGBITS 0000000000002000 002000 000100 00 WA 0 0 8\n"
)


def pe_report(extra_exports: list[str] | None = None):
    windows_symbols = load_exported_symbols(load_profile("windows-x64"))
    header = """ImageFileHeader {
  Machine: IMAGE_FILE_MACHINE_AMD64 (0x8664)
  Characteristics [ (0x2022)
    IMAGE_FILE_DLL (0x2000)
  ]
}
ImageOptionalHeader {
  Magic: 0x20B
}
Sections [
  Section {
    VirtualSize: 0x100
    VirtualAddress: 0x1000
    Characteristics [ (0x60000020)
      IMAGE_SCN_MEM_EXECUTE (0x20000000)
    ]
  }
]
Import {
  Name: KERNEL32.dll
}
Import {
  Name: IMM32.DLL
  Symbol: ImmGetContext (22)
}
DelayImport {
  Name: User32.dll
  Import {
    Symbol: GetMessageW (0)
  }
}
"""
    exports = [*windows_symbols, *(extra_exports or [])]
    return header + "".join(
        f"Export {{\n  Ordinal: {ordinal}\n  Name: {name}\n  RVA: 0x1000\n}}\n"
        for ordinal, name in enumerate(exports, start=1)
    )


class VerifyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.linux = load_profile("linux-x64")
        self.windows = load_profile("windows-x64")

    def test_verify_windows_reports_pe_metadata_and_file_version(self):
        library = self.root / "bin" / "SDL3.dll"
        library.parent.mkdir()
        library.write_bytes(b"dll")
        with (
            patch.object(verify, "require_executable", side_effect=str),
            patch.object(
                verify,
                "capture_cmd",
                side_effect=(pe_report(), "1 VERSIONINFO\n FILEVERSION 3, 4, 22, 0\n"),
            ) as inspect,
        ):
            report = verify.verify_path(self.root, self.windows)

        self.assertEqual(report["format"], "PE32+")
        self.assertEqual(report["version"], "3.4.22")
        self.assertEqual(report["needed"], ["imm32.dll", "kernel32.dll", "user32.dll"])
        self.assertNotIn("SDL_Vulkan_LoadLibrary", report["requiredSymbols"])
        self.assertIn("SDL_GetWindowSurface", report["requiredSymbols"])
        self.assertIn("SDL_ShowFileDialogWithProperties", report["requiredSymbols"])
        self.assertEqual(report["exportedSymbolCount"], len(load_exported_symbols(self.windows)))
        for call in inspect.call_args_list:
            self.assertIn(library, call.args[0])

    def test_standalone_verification_does_not_infer_features_from_build_options(self):
        for target in (self.windows, self.linux):
            library = self.root / target.library
            library.write_bytes(b"external runtime")
            with (
                self.subTest(target=target.name),
                patch.object(
                    verify, "_check_pe_library", return_value={"version": "3.4.22"}
                ),
                patch.object(verify, "_check_elf_library", return_value={}),
                patch.object(verify, "_smoke_load", return_value="3.4.22"),
                patch("libsdl3_build.config._read_json", side_effect=FileNotFoundError),
            ):
                report = verify.verify_path(library, target)
                self.assertEqual(report["version"], "3.4.22")
                self.assertNotIn("features", report)

    def test_windows_rejects_invalid_pe_metadata(self):
        library = self.root / "SDL3.dll"
        library.write_bytes(b"dll")
        api = "SDL_Init"
        cases = (
            ("IMAGE_FILE_MACHINE_AMD64", "IMAGE_FILE_MACHINE_ARM64", "PE32"),
            ("Magic: 0x20B", "Magic: 0x10B", "PE32"),
            ("IMAGE_FILE_DLL", "IMAGE_FILE_EXECUTABLE_IMAGE", "PE32"),
            ("IMM32.DLL", "GDI32.dll", "IME"),
            ("KERNEL32.dll", "libgcc_s_seh-1.dll", "libgcc_s_seh-1.dll"),
            ("User32.dll", "libwinpthread-1.dll", "libwinpthread-1.dll"),
            (f"Name: {api}", f"Symbol: {api}", api),
            (f"{api}\n  RVA: 0x1000", f"{api}\n  RVA: 0x1100", api),
            (f"{api}\n  RVA: 0x1000", f"{api}\n  ForwardedTo: other.{api}", api),
        )
        for original, replacement, error in cases:
            output = pe_report().replace(original, replacement)
            with (
                self.subTest(replacement=replacement),
                patch.object(verify, "require_executable", side_effect=str),
                patch.object(verify, "capture_cmd", return_value=output),
                self.assertRaisesRegex(RuntimeError, error),
            ):
                verify.verify_path(library, self.windows)

    def test_windows_rejects_unexpected_extra_exports(self):
        library = self.root / "SDL3.dll"
        library.write_bytes(b"dll")
        for extra in ("SDL_ShowOpenFileDialog", "JNI_OnLoad", " SDL_Unexpected"):
            with (
                self.subTest(extra=extra),
                patch.object(verify, "require_executable", side_effect=str),
                patch.object(verify, "capture_cmd", return_value=pe_report([extra])),
                self.assertRaisesRegex(RuntimeError, f"unexpected public APIs.*{extra}"),
            ):
                verify.verify_path(library, self.windows)

        data_export = pe_report() + "Export {\n  Ordinal: 999\n  Name: SDL_DataSym\n  RVA: 0x2000\n}\n"
        with (
            patch.object(verify, "require_executable", side_effect=str),
            patch.object(verify, "capture_cmd", return_value=data_export),
            self.assertRaisesRegex(RuntimeError, "unexpected non-function symbols.*SDL_DataSym"),
        ):
            verify.verify_path(library, self.windows)

    def test_windows_rejects_unnamed_ordinal_exports_but_allows_empty_slots(self):
        library = self.root / "SDL3.dll"
        library.write_bytes(b"dll")
        empty = pe_report() + "Export {\n  Ordinal: 999\n  Name: \n  RVA: 0x0\n}\n"
        with (
            patch.object(verify, "require_executable", side_effect=str),
            patch.object(
                verify,
                "capture_cmd",
                side_effect=(empty, "1 VERSIONINFO\n FILEVERSION 3, 4, 22, 0\n"),
            ),
        ):
            verify.verify_path(library, self.windows)

        for rva in ("0x1000", "0x2000"):
            output = empty.replace("RVA: 0x0\n}", f"RVA: {rva}\n}}")
            with (
                self.subTest(rva=rva),
                patch.object(verify, "require_executable", side_effect=str),
                patch.object(verify, "capture_cmd", return_value=output),
                self.assertRaisesRegex(RuntimeError, "unnamed ordinals.*999"),
            ):
                verify.verify_path(library, self.windows)

    def test_windows_requires_valid_sdl3_file_version(self):
        library = self.root / "SDL3.dll"
        library.write_bytes(b"dll")
        for resource in (
            "1 VERSIONINFO\n PRODUCTVERSION 3, 4, 22, 0\n",
            "1 VERSIONINFO\n FILEVERSION 2, 4, 22, 0\n",
        ):
            with (
                self.subTest(resource=resource),
                patch.object(verify, "require_executable", side_effect=str),
                patch.object(verify, "capture_cmd", side_effect=(pe_report(), resource)),
                self.assertRaisesRegex(
                    RuntimeError, "must contain a valid SDL3 FILEVERSION"
                ),
            ):
                verify.verify_path(library, self.windows)

    def test_windows_header_requires_win32_dialog_render_disabled_and_native_ime(self):
        header = self.root / "SDL_build_config.h"
        required = {
            "SDL_VIDEO_DRIVER_WINDOWS",
            "SDL_RENDER_DISABLED",
            "SDL_DISABLE_MMX",
            "SDL_DISABLE_AVX512F",
        }
        enabled = verify.DISABLED_FEATURE_MACROS | required | {"SDL_TRAY_DUMMY"}
        forbidden = {
            "HAVE_XINPUT_H",
            "SDL_DIALOG_DISABLED",
            "SDL_DIALOG_DUMMY",
            "SDL_DISABLE_WINDOWS_IME",
            "SDL_VIDEO_RENDER_D3D",
            "SDL_VIDEO_RENDER_D3D11",
            "SDL_VIDEO_RENDER_D3D12",
            "SDL_VIDEO_VULKAN",
            "SDL_VIDEO_RENDER_VULKAN",
        }
        for macro in (None, *required, *forbidden):
            macros = enabled if macro is None else enabled ^ {macro}
            header.write_text(
                "\n".join(f"#define {item} 1" for item in macros), encoding="utf-8"
            )
            with self.subTest(macro=macro):
                if macro is None:
                    features = verify._check_build_config_header(header, self.windows)
                    self.assertEqual(features["enabledSubsystems"], ["VIDEO", "DIALOG"])
                    self.assertIn("RENDER", features["disabledSubsystems"])
                    self.assertEqual(features["videoDrivers"], ["WINDOWS"])
                    self.assertTrue(features["ime"])
                    self.assertFalse(features["vulkan"])
                    self.assertFalse(features["vulkanRenderer"])
                else:
                    with self.assertRaisesRegex(RuntimeError, macro):
                        verify._check_build_config_header(header, self.windows)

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
            with (
                self.subTest(video=video, renderers=renderers),
                patch.object(verify.ctypes, "CDLL", return_value=runtime),
            ):
                if error is None:
                    self.assertEqual(
                        verify._smoke_load(self.root / "libSDL3.so.0"), "3.4.22"
                    )
                else:
                    with self.assertRaisesRegex(RuntimeError, error):
                        verify._smoke_load(self.root / "libSDL3.so.0")
                runtime.SDL_Quit.assert_called_once_with()

    def test_verify_requires_single_runtime_at_zip_root(self):
        archive_path = self.root / "runtime.zip"
        for target, names in (
            (self.linux, ()),
            (self.linux, ("lib/libSDL3.so.0",)),
            (self.windows, ("libSDL3.so.0",)),
            (self.windows, ("SDL3.dll", "SDL3.lib")),
        ):
            with self.subTest(target=target.name, names=names):
                with zipfile.ZipFile(archive_path, "w") as archive:
                    for name in names:
                        archive.writestr(name, b"file")
                with self.assertRaisesRegex(
                    RuntimeError, f"must contain only {target.library}"
                ):
                    verify.verify_path(archive_path, target)

    def test_library_verification_counts_only_defined_function_api_exports(self):
        required = load_exported_symbols(self.linux)
        symbol_lines = [
            f"  {index}: 0000000000001000    16 FUNC GLOBAL DEFAULT  12 {name}@@SDL3_0"
            for index, name in enumerate(required, start=1)
            if name != "SDL_Init"
        ]
        invalid_symbols = (
            "  99: 0000000000000000     0 NOTYPE GLOBAL DEFAULT UND SDL_Init",
            "  99: 0000000000000000     0 FUNC GLOBAL DEFAULT ABS SDL_Init",
            "  99: 0000000000001000     4 OBJECT GLOBAL DEFAULT  12 SDL_Init",
            "  99: 0000000000002000     4 FUNC GLOBAL DEFAULT  13 SDL_Init",
        )
        for invalid_symbol in invalid_symbols:
            with self.subTest(symbol=invalid_symbol):
                outputs = iter(
                    (
                        "Class: ELF64\nMachine: Advanced Micro Devices X86-64\nType: DYN (Shared object file)",
                        "(SONAME) Library soname: [libSDL3.so.0]\n(NEEDED) Shared library: [libc.so.6]",
                        "Version needs section\n  Name: GLIBC_2.35",
                        ELF_SECTIONS + "\n".join([*symbol_lines, invalid_symbol]),
                    )
                )

                with (
                    patch.object(verify, "require_executable", return_value="readelf"),
                    patch.object(verify, "_readelf", side_effect=outputs),
                    self.assertRaisesRegex(
                        RuntimeError, "missing required public APIs.*SDL_Init"
                    ),
                ):
                    verify._check_elf_library(self.root / "libSDL3.so.0", self.linux)

    def test_elf_rejects_unexpected_extra_exports(self):
        required = load_exported_symbols(self.linux)
        symbol_lines = [
            f"  {index}: 0000000000001000    16 FUNC GLOBAL DEFAULT  12 {name}@@SDL3_0"
            for index, name in enumerate(required, start=1)
        ]
        for extra in ("SDL_ShowOpenFileDialog", "JNI_OnLoad"):
            outputs = iter(
                (
                    "Class: ELF64\nMachine: Advanced Micro Devices X86-64\nType: DYN (Shared object file)",
                    "(SONAME) Library soname: [libSDL3.so.0]\n(NEEDED) Shared library: [libc.so.6]",
                    "Version needs section\n  Name: GLIBC_2.35",
                    ELF_SECTIONS + "\n".join(
                        [
                            *symbol_lines,
                            f"  999: 0000000000001000    16 FUNC GLOBAL DEFAULT  12 {extra}@@SDL3_0",
                        ]
                    ),
                )
            )
            with (
                self.subTest(extra=extra),
                patch.object(verify, "require_executable", return_value="readelf"),
                patch.object(verify, "_readelf", side_effect=outputs),
                self.assertRaisesRegex(
                    RuntimeError, f"unexpected public APIs.*{extra}"
                ),
            ):
                verify._check_elf_library(self.root / "libSDL3.so.0", self.linux)

    def test_elf_requires_symbols_available_to_default_lookup(self):
        symbol_lines = [
            f"  {index}: 0000000000001000 16 FUNC GLOBAL DEFAULT 12 {name}@@SDL3_0"
            for index, name in enumerate(load_exported_symbols(self.linux), start=1)
        ]
        outputs = (
            "Class: ELF64\nMachine: Advanced Micro Devices X86-64\nType: DYN",
            "(SONAME) Library soname: [libSDL3.so.0]",
            "",
            ELF_SECTIONS + "\n".join(symbol_lines).replace("SDL_Init@@", "SDL_Init@"),
        )
        with (
            patch.object(verify, "require_executable", return_value="readelf"),
            patch.object(verify, "_readelf", side_effect=outputs),
            self.assertRaisesRegex(RuntimeError, "missing default symbol versions.*SDL_Init"),
        ):
            verify._check_elf_library(self.root / "libSDL3.so.0", self.linux)

    def test_elf_rejects_non_function_exports_and_accepts_version_nodes(self):
        required = load_exported_symbols(self.linux)
        symbol_lines = [
            f"  {index}: 0000000000001000    16 FUNC GLOBAL DEFAULT  12 {name}@@SDL3_0"
            for index, name in enumerate(required, start=1)
        ]
        version_node = "  99: 0000000000000000 0 OBJECT GLOBAL DEFAULT ABS SDL3_0"
        version_info = "  0x001c: Rev: 1 Flags: none Index: 2 Cnt: 1 Name: SDL3_0"
        for extra in (
            None,
            "  100: 0000000000002000 4 OBJECT GLOBAL DEFAULT 13 SDL_Data",
            "  100: 0000000000002000 4 OBJECT UNIQUE DEFAULT 13 SDL_Unique",
            "  101: 0000000000002000 4 TLS WEAK PROTECTED 13 SDL_TLS",
            "  102: 0000000000001000 4 IFUNC GLOBAL DEFAULT 12 SDL_IFunc",
            "  103: 0000000000000001 0 NOTYPE GLOBAL DEFAULT ABS SDL_Absolute",
        ):
            outputs = iter(
                (
                    "Class: ELF64\nMachine: Advanced Micro Devices X86-64\nType: DYN (Shared object file)",
                    "(SONAME) Library soname: [libSDL3.so.0]",
                    version_info,
                    ELF_SECTIONS + "\n".join([*symbol_lines, version_node, *([extra] if extra else [])]),
                )
            )
            with (
                self.subTest(extra=extra),
                patch.object(verify, "require_executable", return_value="readelf"),
                patch.object(verify, "_readelf", side_effect=outputs),
            ):
                if extra is None:
                    verify._check_elf_library(self.root / "libSDL3.so.0", self.linux)
                else:
                    with self.assertRaisesRegex(RuntimeError, "unexpected non-function symbols"):
                        verify._check_elf_library(self.root / "libSDL3.so.0", self.linux)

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
                            "_check_elf_library",
                            side_effect=RuntimeError("invalid ELF") if fails else None,
                            return_value={},
                        ),
                        patch.object(verify, "_smoke_load"),
                    ):
                        if fails:
                            with self.assertRaisesRegex(RuntimeError, "invalid ELF"):
                                verify.verify_path(
                                    library if direct_file else supplied, self.linux
                                )
                        else:
                            verify.verify_path(
                                library if direct_file else supplied, self.linux
                            )
                    self.assertEqual(library.read_bytes(), b"elf")
                    self.assertEqual(notes.read_text(encoding="utf-8"), "keep")

    def test_verify_removes_only_its_extracted_zip_directory(self):
        archive_path = self.root / "runtime.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("libSDL3.so.0", b"elf")
        for fails in (False, True):
            extracted = []

            def check_library(library, target, *, extracted=extracted, fails=fails):
                self.assertEqual(target, self.linux)
                extracted.append(library)
                self.assertEqual(library.read_bytes(), b"elf")
                if fails:
                    raise RuntimeError("invalid ELF")
                return {}

            with (
                self.subTest(fails=fails),
                patch.object(verify, "_check_elf_library", side_effect=check_library),
                patch.object(verify, "_smoke_load"),
            ):
                if fails:
                    with self.assertRaisesRegex(RuntimeError, "invalid ELF"):
                        verify.verify_path(archive_path, self.linux)
                else:
                    verify.verify_path(archive_path, self.linux)
            self.assertFalse(extracted[0].parent.exists())
            self.assertTrue(archive_path.is_file())

    def test_verify_rejects_symlink_entry_in_zip(self):
        archive_path = self.root / "symlink.zip"
        info = zipfile.ZipInfo("libSDL3.so.0")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr(info, b"libSDL3.so.0.8.9")
        with self.assertRaisesRegex(RuntimeError, "cannot be a symlink"):
            verify.verify_path(archive_path, self.linux)


if __name__ == "__main__":
    unittest.main()
