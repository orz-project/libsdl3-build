from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from libsdl3_build.config import load_build_config, load_profile, load_source
from libsdl3_build.verify import _check_build_config_header


class ConfigTests(unittest.TestCase):
    def test_dependency_is_a_pinned_sdl_release(self):
        source = load_source()
        self.assertRegex(source.tag, r"^release-3\.[0-9]+\.[0-9]+$")
        self.assertEqual(source.tag, f"release-{source.version}")
        self.assertGreaterEqual(source.revision, 1)
        self.assertEqual(source.artifact_id, f"{source.version}-r{source.revision}")
        self.assertRegex(source.commit, r"^[0-9a-f]{40}$")

    def test_load_source_rejects_invalid_revision(self):
        original = Path(__file__).parents[1] / "dependencies.json"
        import json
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

    def test_only_linux_x64_is_supported(self):
        target = load_profile()
        self.assertEqual(target.name, "linux-x64")
        self.assertEqual(target.cpu, "x86_64")
        self.assertEqual(target.glibc_max, (2, 43))
        with self.assertRaises(ValueError):
            load_profile("windows-x64")

    def test_window_vulkan_profile_disables_unused_media_subsystems(self):
        config = load_build_config()
        self.assertEqual(config["buildType"], "MinSizeRel")
        self.assertEqual(config["march"], "x86-64-v2")
        self.assertEqual(config["lto"], "full")
        for flag in (
            "-Oz",
            "-DNDEBUG",
            "-fno-ident",
            "-fno-math-errno",
            "-fno-semantic-interposition",
            "-fno-plt",
        ):
            self.assertIn(flag, config["cflags"])
        for flag in (
            "-Wl,--gc-sections",
            "-Wl,--icf=safe",
            "-Wl,-O2",
            "-Wl,--as-needed",
            "-Wl,-z,relro",
            "-Wl,-z,now",
            "-Wl,-z,pack-relative-relocs",
            "-Wl,--lto-O2",
            "-Wl,--threads={jobs}",
            "-Wl,--lto-partitions={jobs}",
        ):
            self.assertIn(flag, config["ldflags"])

        options = config["cmakeOptions"]
        self.assertEqual(options["CMAKE_INTERPROCEDURAL_OPTIMIZATION"], "OFF")
        self.assertEqual(options["SDL_VIDEO"], "ON")
        self.assertEqual(options["SDL_VULKAN"], "ON")
        self.assertEqual(options["SDL_WAYLAND"], "ON")
        self.assertEqual(options["SDL_X11"], "ON")
        for name in (
            "SDL_AUDIO",
            "SDL_GPU",
            "SDL_RENDER",
            "SDL_CAMERA",
            "SDL_JOYSTICK",
            "SDL_TRAY",
            "SDL_DLOPEN_NOTES",
            "SDL_TESTS",
            "SDL_EXAMPLES",
        ):
            self.assertEqual(options[name], "OFF")
        self.assertEqual(options["SDL_RELOCATABLE"], "ON")
        self.assertEqual(options["SDL_RPATH"], "OFF")

    def test_load_build_config_rejects_invalid_tuning_settings(self):
        import copy
        import json

        base = load_build_config()
        mutations = (
            lambda d: d.__setitem__("buildType", "Fast"),
            lambda d: d.__setitem__("march", ""),
            lambda d: d.__setitem__("lto", "invalid"),
            lambda d: d.__setitem__("cflags", []),
            lambda d: d.__setitem__("ldflags", ["bad\nflag"]),
            lambda d: d["cmakeOptions"].__setitem__("CMAKE_INTERPROCEDURAL_OPTIMIZATION", "ON"),
            lambda d: d["cmakeOptions"].__setitem__("CMAKE_INTERPROCEDURAL_OPTIMIZATION_MINSIZEREL", "ON"),
            lambda d: d["cmakeOptions"].__setitem__("CMAKE_INTERPROCEDURAL_OPTIMIZATION_RELEASE", "ON"),
            lambda d: d["cmakeOptions"].__setitem__("CMAKE_INTERPROCEDURAL_OPTIMIZATION_RELWITHDEBINFO", "ON"),
            lambda d: d["cmakeOptions"].__setitem__("CMAKE_INTERPROCEDURAL_OPTIMIZATION_DEBUG", "ON"),
            lambda d: d["cmakeOptions"].__setitem__("CMAKE_INTERPROCEDURAL_OPTIMIZATION_MinSizeRel", "ON"),
            lambda d: d["cmakeOptions"].__setitem__("CMAKE_INTERPROCEDURAL_OPTIMIZATION_release", "ON"),
            lambda d: d["cmakeOptions"].__setitem__("CMAKE_C_FLAGS", "OFF"),
            lambda d: d["cmakeOptions"].__setitem__("CMAKE_C_FLAGS_MINSIZEREL", "OFF"),
            lambda d: d["cmakeOptions"].__setitem__("CMAKE_EXE_LINKER_FLAGS", "OFF"),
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
            "SDL_RENDER_DISABLED",
            "SDL_CAMERA_DISABLED",
            "SDL_JOYSTICK_DISABLED",
            "SDL_HAPTIC_DISABLED",
            "SDL_HIDAPI_DISABLED",
            "SDL_POWER_DISABLED",
            "SDL_SENSOR_DISABLED",
            "SDL_DIALOG_DISABLED",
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
        self.assertEqual(features["videoDrivers"], ["WAYLAND", "X11"])
        self.assertTrue(features["vulkan"])


if __name__ == "__main__":
    unittest.main()
