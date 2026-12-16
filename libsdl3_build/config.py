"""Validated configuration for the supported SDL3 targets."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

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
    library_dir: str
    glibc_max: tuple[int, int] | None

    @property
    def config_name(self) -> str:
        return "windows-build-config.json" if self.system == "windows" else "linux-build-config.json"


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
    if name not in ("linux-x64", "windows-x64") or not isinstance(record, dict):
        raise ValueError(f"Unsupported build target: {name}")
    if name == "linux-x64":
        if record.get("system") != "linux" or record.get("cpu") != "x86_64":
            raise ValueError("linux-x64 must target Linux x86_64")
        match = re.fullmatch(r"([0-9]+)\.([0-9]+)", record.get("glibcMax", ""))
        if not match:
            raise ValueError("glibcMax must be a major.minor version")
        glibc_max = (int(match.group(1)), int(match.group(2)))
        expected_library, expected_dir = "libSDL3.so.0", "lib"
    else:
        if record.get("system") != "windows" or record.get("cpu") != "x86_64":
            raise ValueError("windows-x64 must target Windows x86_64")
        glibc_max = None
        expected_library, expected_dir = "SDL3.dll", "bin"
    if record.get("library") != expected_library or record.get("libraryDir") != expected_dir:
        raise ValueError(f"{name} has an unexpected shared-library install location")
    return TargetProfile(
        name=name,
        system=record["system"],
        cpu=record["cpu"],
        library=record["library"],
        library_dir=record["libraryDir"],
        glibc_max=glibc_max,
    )


def _validate_flag_list(values: object, context: str, filename: str) -> None:
    if not isinstance(values, list) or not values:
        raise ValueError(f"{filename} {context} must be a non-empty list")
    for item in values:
        if (
            not isinstance(item, str)
            or not item.strip()
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in item)
        ):
            raise ValueError(f"Invalid flag in {context}: {item!r}")


def load_build_config(path: Path | None = None, *, target: TargetProfile | None = None) -> dict:
    target = target or load_profile()
    path = path or ROOT / target.config_name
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
    _validate_flag_list(config.get("cflags"), "cflags", path.name)
    _validate_flag_list(config.get("ldflags"), "ldflags", path.name)

    options = config.get("cmakeOptions")
    if not isinstance(options, dict):
        raise TypeError(f"{path.name} must define cmakeOptions")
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
        "SDL_OFFSCREEN",
        "SDL_DUMMYVIDEO",
        "SDL_MMX",
        "SDL_AVX512F",
        "SDL_TEST_LIBRARY",
        "SDL_TESTS",
        "SDL_EXAMPLES",
    }
    required_on = {
        "SDL_DIALOG",
        "SDL_VIDEO",
    }
    if target.system == "linux":
        required_off.update({"SDL_KMSDRM", "SDL_FRIBIDI", "SDL_LIBTHAI"})
        required_on.update(
            {
                "SDL_RENDER",
                "SDL_DEPS_SHARED",
                "SDL_VULKAN",
                "SDL_RENDER_VULKAN",
                "SDL_WAYLAND",
                "SDL_WAYLAND_SHARED",
                "SDL_X11",
                "SDL_X11_SHARED",
                "SDL_DBUS",
                "SDL_IBUS",
            }
        )
    else:
        required_off.update({
            "SDL_RENDER",
            "SDL_XINPUT",
            "SDL_DISABLE_WINDOWS_IME",
            "SDL_VULKAN",
            "SDL_RENDER_VULKAN",
            "SDL_RENDER_D3D",
            "SDL_RENDER_D3D11",
            "SDL_RENDER_D3D12",
        })
        required_on.add("SDL_DIRECTX")
    for keys, expected in ((required_off, "OFF"), (required_on, "ON")):
        for option in sorted(keys):
            if options.get(option) != expected:
                raise ValueError(f"{target.name} requires {option}={expected}")
    if options.get("SDL_SHARED") != "ON" or options.get("SDL_STATIC") != "OFF":
        raise ValueError("The SDL profile must build only a shared runtime")
    return config


def load_exported_symbols(
    target: TargetProfile | None = None, path: Path | None = None
) -> list[str]:
    target = target or load_profile()
    path = path or ROOT / "exported-symbols.json"
    data = _read_json(path)
    expected_keys = {"common", "linux-x64", "windows-x64"}
    if not isinstance(data, dict) or set(data) != expected_keys:
        raise ValueError(
            f"{path.name} must define exactly keys {sorted(expected_keys)}"
        )

    groups: dict[str, set[str]] = {}
    for key in sorted(expected_keys):
        raw = data[key]
        if not isinstance(raw, list):
            raise ValueError(f"{path.name}['{key}'] must be a list of symbol names")
        seen: set[str] = set()
        for item in raw:
            if not isinstance(item, str) or not re.fullmatch(r"SDL_[A-Za-z0-9_]+", item):
                raise ValueError(f"Invalid SDL export symbol in {path.name}['{key}']: {item!r}")
            if item in seen:
                raise ValueError(f"Duplicate symbol in {path.name}['{key}']: {item}")
            seen.add(item)
        groups[key] = seen

    if not groups["common"]:
        raise ValueError(f"{path.name}['common'] must not be empty")
    for platform_key in ("linux-x64", "windows-x64"):
        overlap = groups["common"] & groups[platform_key]
        if overlap:
            raise ValueError(
                f"{path.name}['{platform_key}'] overlaps with common: {sorted(overlap)}"
            )
    return sorted(groups["common"] | groups[target.name])
