from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from libsdl3_build.config import load_build_config, load_profile, load_source
from libsdl3_build.verify import _check_build_config_header


class ConfigTests(unittest.TestCase):
    def test_load_profile_rejects_unsupported_target(self):
        with self.assertRaisesRegex(ValueError, "Unsupported build target"):
            load_profile("windows-x64")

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
                path = Path(td) / "build-config.json"
                path.write_text(json.dumps(candidate), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_build_config(path)

    def test_build_header_requires_expected_linux_backends(self):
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
                for name in enabled | disabled
            ]
            header.write_text(
                "\n".join(lines),
                encoding="utf-8",
            )
            features = _check_build_config_header(header)
            self.assertIn("DIALOG", features["enabledSubsystems"])
            self.assertNotIn("DIALOG", features["disabledSubsystems"])
            self.assertIn("RENDER", features["enabledSubsystems"])
            self.assertTrue(features["vulkanRenderer"])
            for macro in ("SDL_DIALOG_DISABLED", "SDL_DIALOG_DUMMY", "SDL_RENDER_DISABLED"):
                header.write_text("\n".join([*lines, f"#define {macro} 1"]), encoding="utf-8")
                with self.subTest(macro=macro), self.assertRaisesRegex(RuntimeError, "Required SDL subsystem is unavailable"):
                    _check_build_config_header(header)
            header.write_text("\n".join(line for line in lines if "SDL_VIDEO_RENDER_VULKAN" not in line), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "SDL_VIDEO_RENDER_VULKAN"):
                _check_build_config_header(header)
        self.assertEqual(features["videoDrivers"], ["WAYLAND", "X11"])
        self.assertTrue(features["vulkan"])


if __name__ == "__main__":
    unittest.main()
