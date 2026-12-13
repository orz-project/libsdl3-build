"""Validated configuration for the single supported SDL3 target."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from . import ROOT


@dataclass(frozen=True)
class SdlSource:
    repository: str
    tag: str | None
    version: str
    commit: str
    date: str
    revision: int = 1

    @property
    def artifact_id(self) -> str:
        if self.tag is None:
            return f"{self.version}-{self.commit[:12]}"
        return f"{self.version}-r{self.revision}"


@dataclass(frozen=True)
class TargetProfile:
    name: str
    system: str
    cpu: str
    library: str
    glibc_max: tuple[int, int]


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_source(path=ROOT / "dependencies.json") -> SdlSource:
    record = _read_json(path).get("sdl")
    if not isinstance(record, dict):
        raise TypeError("dependencies.json must contain an SDL source record")
    commit = record.get("commit", "")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("SDL commit must be a full lowercase Git SHA-1")
    if record.get("repository") != "https://github.com/libsdl-org/SDL.git":
        raise ValueError("Unexpected SDL repository URL")
    if not re.fullmatch(r"release-[0-9]+\.[0-9]+\.[0-9]+", record.get("tag", "")):
        raise ValueError("SDL source must use a versioned release tag")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", record.get("version", "")):
        raise ValueError("SDL version must be a semantic version")
    if record["tag"].removeprefix("release-") != record["version"]:
        raise ValueError("SDL tag and version do not match")
    revision = record.get("revision")
    if type(revision) is not int or revision < 1:
        raise ValueError("SDL revision must be a positive integer")
    return SdlSource(**record)


def load_profile(name="linux-x64", path=ROOT / "targets.json") -> TargetProfile:
    record = _read_json(path).get(name)
    if name != "linux-x64" or not isinstance(record, dict):
        raise ValueError(f"Unsupported build target: {name}")
    if record.get("system") != "linux" or record.get("cpu") != "x86_64":
        raise ValueError("linux-x64 must target Linux x86_64")
    match = re.fullmatch(r"([0-9]+)\.([0-9]+)", record.get("glibcMax", ""))
    if not match:
        raise ValueError("glibcMax must be a major.minor version")
    return TargetProfile(
        name=name,
        system=record["system"],
        cpu=record["cpu"],
        library=record["library"],
        glibc_max=(int(match.group(1)), int(match.group(2))),
    )


def _validate_flag_list(values: object, context: str) -> None:
    if not isinstance(values, list) or not values:
        raise ValueError(f"build-config.json {context} must be a non-empty list")
    for item in values:
        if (
            not isinstance(item, str)
            or not item.strip()
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in item)
        ):
            raise ValueError(f"Invalid flag in {context}: {item!r}")


def load_build_config(path=ROOT / "build-config.json") -> dict:
    config = _read_json(path)
    build_type = config.get("buildType")
    if build_type not in ("MinSizeRel", "Release", "RelWithDebInfo", "Debug"):
        raise ValueError(f"Unsupported buildType: {build_type!r}")
    march = config.get("march")
    if (
        not isinstance(march, str)
        or not march.strip()
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in march)
    ):
        raise ValueError(f"Invalid march value: {march!r}")
    lto = config.get("lto")
    if lto not in ("full", "thin"):
        raise ValueError(f"Unsupported lto mode: {lto!r}")
    _validate_flag_list(config.get("cflags"), "cflags")
    _validate_flag_list(config.get("ldflags"), "ldflags")

    options = config.get("cmakeOptions")
    if not isinstance(options, dict):
        raise TypeError("build-config.json must define cmakeOptions")
    for option, value in options.items():
        if not re.fullmatch(r"SDL_[A-Z0-9_]+|CMAKE_[A-Z0-9_]+", option):
            raise ValueError(f"Invalid CMake option: {option}")
        if re.fullmatch(r"CMAKE_.*_FLAGS(?:_[A-Z0-9]+)?", option):
            raise ValueError(f"Compiler and linker flags are defined outside cmakeOptions: {option}")
        if value not in ("ON", "OFF", "disabled"):
            raise ValueError(f"Invalid value for {option}: {value}")
    if options.get("CMAKE_INTERPROCEDURAL_OPTIMIZATION") != "OFF":
        raise ValueError("CMAKE_INTERPROCEDURAL_OPTIMIZATION must be OFF when explicit LTO flags are used")
    for option, value in options.items():
        if option.startswith("CMAKE_INTERPROCEDURAL_OPTIMIZATION_") and value != "OFF":
            raise ValueError(f"{option} must be OFF when explicit LTO flags are used")
    required_off = {
        "SDL_AUDIO",
        "SDL_GPU",
        "SDL_CAMERA",
        "SDL_JOYSTICK",
        "SDL_HAPTIC",
        "SDL_HIDAPI",
        "SDL_POWER",
        "SDL_SENSOR",
        "SDL_TRAY",
        "SDL_OPENGL",
        "SDL_OPENGLES",
        "SDL_KMSDRM",
        "SDL_OFFSCREEN",
        "SDL_DUMMYVIDEO",
        "SDL_TEST_LIBRARY",
        "SDL_TESTS",
        "SDL_EXAMPLES",
    }
    required_on = {
        "SDL_RENDER",
        "SDL_RENDER_VULKAN",
        "SDL_DIALOG",
        "SDL_VIDEO",
        "SDL_VULKAN",
        "SDL_WAYLAND",
        "SDL_WAYLAND_SHARED",
        "SDL_X11",
        "SDL_X11_SHARED",
        "SDL_DBUS",
        "SDL_IBUS",
        "SDL_DEPS_SHARED",
    }
    if any(options.get(option) != "OFF" for option in required_off):
        raise ValueError("The SDL profile must keep unneeded media and test features disabled")
    if any(options.get(option) != "ON" for option in required_on):
        raise ValueError("The SDL profile must include Linux window, dialog, Wayland, X11, Vulkan, and Vulkan renderer support")
    if options.get("SDL_SHARED") != "ON" or options.get("SDL_STATIC") != "OFF":
        raise ValueError("The SDL profile must build only a shared runtime")
    return config
