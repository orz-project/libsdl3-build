from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from libsdl3_build.config import (
    load_build_config,
    load_exported_symbols,
    load_profile,
    load_source,
)
from libsdl3_build.verify import _check_build_config_header


class ConfigTests(unittest.TestCase):
    def test_load_profile_rejects_unsupported_target(self):
        with self.assertRaisesRegex(ValueError, "Unsupported build target"):
            load_profile("windows-arm64")

    def test_windows_has_distinct_runtime_and_cmake_options(self):
        windows = load_profile("windows-x64")
        self.assertEqual((windows.library_dir, windows.library), ("bin", "SDL3.dll"))
        self.assertIsNone(windows.glibc_max)
        config = load_build_config(target=windows)
        options = config["cmakeOptions"]
        for option, expected in (
            ("SDL_RENDER", "OFF"),
            ("SDL_XINPUT", "OFF"),
            ("SDL_MMX", "OFF"),
            ("SDL_AVX512F", "OFF"),
            ("SDL_DIALOG", "ON"),
            ("SDL_VIDEO", "ON"),
            ("SDL_VULKAN", "OFF"),
            ("SDL_RENDER_VULKAN", "OFF"),
            ("SDL_RENDER_D3D12", "OFF"),
        ):
            with self.subTest(option=option), tempfile.TemporaryDirectory() as td:
                self.assertEqual(options[option], expected)
                candidate = copy.deepcopy(config)
                candidate["cmakeOptions"][option] = "OFF" if expected == "ON" else "ON"
                path = Path(td) / "windows-build-config.json"
                path.write_text(json.dumps(candidate), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_build_config(path, target=windows)

    def test_load_source_rejects_invalid_revision(self):
        original = Path(__file__).parents[1] / "dependencies.json"
        base = json.loads(original.read_text(encoding="utf-8"))
        for invalid in (None, False, True, 0, -1, "1"):
            with self.subTest(revision=invalid), tempfile.TemporaryDirectory() as td:
                candidate = {"sdl": dict(base["sdl"])}
                if invalid is None:
                    candidate["sdl"].pop("revision", None)
                else:
                    candidate["sdl"]["revision"] = invalid
                path = Path(td) / "dependencies.json"
                path.write_text(json.dumps(candidate), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "revision"):
                    load_source(path)

    def test_load_build_config_rejects_invalid_tuning_settings(self):
        base = load_build_config()
        mutations = (
            lambda d: d.__setitem__("buildType", "Fast"),
            lambda d: d["cmakeOptions"].__setitem__("SDL_DIALOG", "OFF"),
            lambda d: d["cmakeOptions"].__setitem__("SDL_RENDER", "OFF"),
            lambda d: d["cmakeOptions"].__setitem__("SDL_RENDER_VULKAN", "OFF"),
            lambda d: d["cmakeOptions"].__setitem__("SDL_FRIBIDI", "ON"),
            lambda d: d["cmakeOptions"].__setitem__("SDL_LIBTHAI", "ON"),
            lambda d: d["cmakeOptions"].__setitem__("SDL_MMX", "ON"),
            lambda d: d["cmakeOptions"].__setitem__("SDL_AVX512F", "ON"),
            lambda d: d.__setitem__("march", ""),
            lambda d: d.__setitem__("lto", "invalid"),
            lambda d: d.__setitem__("cflags", []),
            lambda d: d.__setitem__("ldflags", ["bad\nflag"]),
            lambda d: d["cmakeOptions"].__setitem__("CMAKE_INTERPROCEDURAL_OPTIMIZATION", "ON"),
            lambda d: d["cmakeOptions"].__setitem__("CMAKE_INTERPROCEDURAL_OPTIMIZATION_MINSIZEREL", "ON"),
            lambda d: d["cmakeOptions"].__setitem__("CMAKE_C_FLAGS", "OFF"),
            lambda d: d["cmakeOptions"].__setitem__("CMAKE_C_FLAGS_MINSIZEREL", "OFF"),
            lambda d: d["cmakeOptions"].__setitem__("CMAKE_SHARED_LINKER_FLAGS", "OFF"),
        )
        for mutate in mutations:
            candidate = copy.deepcopy(base)
            mutate(candidate)
            with self.subTest(candidate=candidate), tempfile.TemporaryDirectory() as td:
                path = Path(td) / "linux-build-config.json"
                path.write_text(json.dumps(candidate), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_build_config(path)

    def test_build_header_requires_expected_linux_backends(self):
        linux = load_profile("linux-x64")
        enabled = {
            "SDL_VIDEO_DRIVER_WAYLAND",
            "SDL_VIDEO_DRIVER_X11",
            "SDL_VIDEO_VULKAN",
            "SDL_VIDEO_RENDER_VULKAN",
            "SDL_USE_IME",
            "HAVE_DBUS_DBUS_H",
            "HAVE_IBUS_IBUS_H",
            "SDL_VIDEO_DRIVER_WAYLAND_DYNAMIC",
            "SDL_VIDEO_DRIVER_WAYLAND_DYNAMIC_CURSOR",
            "SDL_VIDEO_DRIVER_WAYLAND_DYNAMIC_EGL",
            "SDL_VIDEO_DRIVER_WAYLAND_DYNAMIC_LIBDECOR",
            "SDL_VIDEO_DRIVER_WAYLAND_DYNAMIC_XKBCOMMON",
            "SDL_VIDEO_DRIVER_X11_DYNAMIC",
            "SDL_VIDEO_DRIVER_X11_DYNAMIC_XCURSOR",
            "SDL_VIDEO_DRIVER_X11_DYNAMIC_XINPUT2",
            "SDL_VIDEO_DRIVER_X11_DYNAMIC_XRANDR",
            "SDL_VIDEO_DRIVER_X11_XCURSOR",
            "SDL_VIDEO_DRIVER_X11_XINPUT2",
            "SDL_VIDEO_DRIVER_X11_XRANDR",
        }
        disabled = {
            "SDL_AUDIO_DISABLED",
            "SDL_GPU_DISABLED",
            "SDL_CAMERA_DISABLED",
            "SDL_JOYSTICK_DISABLED",
            "SDL_HAPTIC_DISABLED",
            "SDL_HIDAPI_DISABLED",
            "SDL_POWER_DISABLED",
            "SDL_SENSOR_DISABLED",
            "SDL_TRAY_DUMMY",
        }
        with tempfile.TemporaryDirectory() as temporary:
            header = Path(temporary) / "SDL_build_config.h"
            dynamic_macros = {
                name for name in enabled if "_DYNAMIC" in name
            }
            lines = [
                f'#define {name} "runtime-library.so"'
                if name in dynamic_macros
                else f"#define {name} 1"
                for name in enabled | disabled | {"SDL_DISABLE_MMX", "SDL_DISABLE_AVX512F"}
            ]
            header.write_text(
                "\n".join(lines),
                encoding="utf-8",
            )
            features = _check_build_config_header(header, linux)
            self.assertIn("DIALOG", features["enabledSubsystems"])
            self.assertNotIn("DIALOG", features["disabledSubsystems"])
            self.assertIn("RENDER", features["enabledSubsystems"])
            self.assertTrue(features["vulkanRenderer"])
            for macro in (
                "SDL_DIALOG_DISABLED", "SDL_DIALOG_DUMMY", "SDL_RENDER_DISABLED",
                "HAVE_FRIBIDI_H", "HAVE_LIBTHAI_H",
            ):
                header.write_text("\n".join([*lines, f"#define {macro} 1"]), encoding="utf-8")
                with self.subTest(macro=macro), self.assertRaisesRegex(RuntimeError, "Required SDL subsystem is unavailable"):
                    _check_build_config_header(header, linux)
            header.write_text("\n".join(line for line in lines if "SDL_VIDEO_RENDER_VULKAN" not in line), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "SDL_VIDEO_RENDER_VULKAN"):
                _check_build_config_header(header, linux)
        self.assertEqual(features["videoDrivers"], ["WAYLAND", "X11"])
        self.assertTrue(features["vulkan"])

    def test_load_exported_symbols_loads_manifest_and_rejects_invalid_inputs(self):
        linux_symbols = load_exported_symbols(load_profile("linux-x64"))
        windows_symbols = load_exported_symbols(load_profile("windows-x64"))
        self.assertEqual(len(linux_symbols), 78)
        self.assertEqual(len(windows_symbols), 67)
        self.assertIn("SDL_GetWindowTitle", linux_symbols)
        self.assertIn("SDL_GetWindowTitle", windows_symbols)
        self.assertIn("SDL_Vulkan_CreateSurface", linux_symbols)
        self.assertNotIn("SDL_Vulkan_CreateSurface", windows_symbols)
        self.assertNotIn("SDL_ShowOpenFileDialog", linux_symbols)

        invalid_manifests = (
            {"common": ["SDL_Init"], "linux-x64": []},
            {"common": [], "linux-x64": [], "windows-x64": []},
            {"common": ["SDL_Init", "SDL_Init"], "linux-x64": [], "windows-x64": []},
            {"common": ["JNI_OnLoad"], "linux-x64": [], "windows-x64": []},
            {"common": ["SDL_Init"], "linux-x64": ["SDL_Init"], "windows-x64": []},
        )
        for manifest in invalid_manifests:
            with self.subTest(manifest=manifest), tempfile.TemporaryDirectory() as td:
                path = Path(td) / "exported-symbols.json"
                path.write_text(json.dumps(manifest), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_exported_symbols(load_profile("linux-x64"), path)


if __name__ == "__main__":
    unittest.main()
