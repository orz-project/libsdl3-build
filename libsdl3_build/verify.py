"""ABI, dependency, feature-profile, and load smoke checks."""

from __future__ import annotations

import ctypes
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from .config import load_build_config, load_profile
from .process import capture_cmd, require_executable

SYSTEM_LIBRARIES = {
    "libc.so.6",
    "libdl.so.2",
    "libgcc_s.so.1",
    "libm.so.6",
    "libpthread.so.0",
    "librt.so.1",
}

REQUIRED_SYMBOLS = {
    "SDL_BlitSurface",
    "SDL_CreateProperties",
    "SDL_CreateSurfaceFrom",
    "SDL_CreateSystemCursor",
    "SDL_CreateWindow",
    "SDL_CreateWindowWithProperties",
    "SDL_DestroyCursor",
    "SDL_DestroyProperties",
    "SDL_DestroySurface",
    "SDL_DestroyWindow",
    "SDL_GetClipboardText",
    "SDL_GetCurrentVideoDriver",
    "SDL_GetDisplayContentScale",
    "SDL_GetDisplayForPoint",
    "SDL_GetDisplayForWindow",
    "SDL_GetDisplayUsableBounds",
    "SDL_GetDisplays",
    "SDL_GetError",
    "SDL_GetNumRenderDrivers",
    "SDL_GetNumVideoDrivers",
    "SDL_GetNumberProperty",
    "SDL_GetPointerProperty",
    "SDL_GetPrimaryDisplay",
    "SDL_GetRenderDriver",
    "SDL_GetStringProperty",
    "SDL_GetVersion",
    "SDL_GetVideoDriver",
    "SDL_GetWindowDisplayScale",
    "SDL_GetWindowFlags",
    "SDL_GetWindowID",
    "SDL_GetWindowPosition",
    "SDL_GetWindowProperties",
    "SDL_GetWindowSize",
    "SDL_GetWindowSizeInPixels",
    "SDL_GetWindowSurface",
    "SDL_GetWindows",
    "SDL_HideWindow",
    "SDL_Init",
    "SDL_MaximizeWindow",
    "SDL_MinimizeWindow",
    "SDL_OpenURL",
    "SDL_PollEvent",
    "SDL_PushEvent",
    "SDL_Quit",
    "SDL_RaiseWindow",
    "SDL_RegisterEvents",
    "SDL_RestoreWindow",
    "SDL_SetBooleanProperty",
    "SDL_SetClipboardText",
    "SDL_SetCursor",
    "SDL_SetHint",
    "SDL_SetNumberProperty",
    "SDL_SetPointerProperty",
    "SDL_SetStringProperty",
    "SDL_SetSurfaceBlendMode",
    "SDL_SetTextInputArea",
    "SDL_SetWindowAlwaysOnTop",
    "SDL_SetWindowFullscreen",
    "SDL_SetWindowIcon",
    "SDL_SetWindowMinimumSize",
    "SDL_SetWindowPosition",
    "SDL_SetWindowSize",
    "SDL_ShowFileDialogWithProperties",
    "SDL_ShowOpenFileDialog",
    "SDL_ShowOpenFolderDialog",
    "SDL_ShowSaveFileDialog",
    "SDL_ShowSimpleMessageBox",
    "SDL_ShowWindow",
    "SDL_StartTextInput",
    "SDL_StopTextInput",
    "SDL_UpdateWindowSurface",
    "SDL_Vulkan_CreateSurface",
    "SDL_Vulkan_DestroySurface",
    "SDL_Vulkan_GetInstanceExtensions",
    "SDL_Vulkan_GetVkGetInstanceProcAddr",
    "SDL_Vulkan_LoadLibrary",
    "SDL_Vulkan_UnloadLibrary",
    "SDL_WaitEventTimeout",
    "SDL_free",
    "SDL_strnlen",
}

DISABLED_FEATURE_MACROS = {
    "SDL_AUDIO_DISABLED",
    "SDL_GPU_DISABLED",
    "SDL_CAMERA_DISABLED",
    "SDL_JOYSTICK_DISABLED",
    "SDL_HAPTIC_DISABLED",
    "SDL_HIDAPI_DISABLED",
    "SDL_POWER_DISABLED",
    "SDL_SENSOR_DISABLED",
}

DYNAMIC_FEATURE_MACROS = {
    "SDL_VIDEO_DRIVER_WAYLAND_DYNAMIC",
    "SDL_VIDEO_DRIVER_WAYLAND_DYNAMIC_CURSOR",
    "SDL_VIDEO_DRIVER_WAYLAND_DYNAMIC_EGL",
    "SDL_VIDEO_DRIVER_WAYLAND_DYNAMIC_LIBDECOR",
    "SDL_VIDEO_DRIVER_WAYLAND_DYNAMIC_XKBCOMMON",
    "SDL_VIDEO_DRIVER_X11_DYNAMIC",
    "SDL_VIDEO_DRIVER_X11_DYNAMIC_XCURSOR",
    "SDL_VIDEO_DRIVER_X11_DYNAMIC_XINPUT2",
    "SDL_VIDEO_DRIVER_X11_DYNAMIC_XRANDR",
}


def _extract_zip(path: Path, destination: Path) -> Path:
    expected_name = load_profile().library
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        if len(infos) != 1 or infos[0].filename != expected_name:
            names = [info.filename for info in infos]
            raise RuntimeError(
                f"SDL package ZIP must contain only {expected_name}, got: {names}"
            )
        info = infos[0]
        member = PurePosixPath(info.filename)
        if member.is_absolute() or ".." in member.parts:
            raise ValueError(f"Unsafe archive member: {info.filename}")
        if info.is_dir():
            raise RuntimeError(f"SDL package entry cannot be a directory: {info.filename}")
        mode = info.external_attr >> 16
        if mode & 0o170000 == 0o120000:
            raise RuntimeError(f"SDL package entry cannot be a symlink: {info.filename}")
        data = archive.read(info)
        if not data:
            raise RuntimeError(f"SDL package entry is empty: {info.filename}")
        output = destination / expected_name
        output.write_bytes(data)
        return output


def _find_library(path: Path) -> tuple[Path, Path | None]:
    library_name = load_profile().library
    if path.is_file() and path.suffix == ".zip":
        temporary = Path(tempfile.mkdtemp(prefix="libsdl3-verify-"))
        try:
            library = _extract_zip(path, temporary)
        except BaseException:
            shutil.rmtree(temporary, ignore_errors=True)
            raise
        return library, temporary
    if path.is_dir():
        for candidate in (path / library_name, path / "lib" / library_name):
            if candidate.is_file():
                return candidate, None
        raise RuntimeError(f"Could not locate {library_name} under {path}")
    if path.name == library_name and path.is_file():
        return path, None
    raise RuntimeError(f"Expected an SDL library, package ZIP, or install prefix: {path}")


def _readelf(executable: str, *args: str, library: Path) -> str:
    return capture_cmd([executable, *args, library])


def _check_library(library: Path) -> dict:
    readelf = require_executable("readelf")
    header = _readelf(readelf, "-hW", library=library)
    if "ELF64" not in header or "Advanced Micro Devices X86-64" not in header:
        raise RuntimeError("SDL runtime must be an ELF64 x86_64 shared library")
    if not re.search(r"Type:\s+DYN", header):
        raise RuntimeError("SDL runtime is not an ELF shared object")

    dynamic = _readelf(readelf, "-dW", library=library)
    soname = re.search(r"\(SONAME\).*\[(.*?)\]", dynamic)
    if soname is None or soname.group(1) != "libSDL3.so.0":
        raise RuntimeError("SDL runtime must have SONAME libSDL3.so.0")
    if "(RPATH)" in dynamic or "(RUNPATH)" in dynamic:
        raise RuntimeError("SDL runtime must not contain RPATH or RUNPATH")
    needed = set(re.findall(r"\(NEEDED\).*\[(.*?)\]", dynamic))
    unexpected = needed - SYSTEM_LIBRARIES
    if unexpected:
        raise RuntimeError(f"Unexpected shared library dependencies: {sorted(unexpected)}")

    target = load_profile()
    versions = _readelf(readelf, "--version-info", "-W", library=library)
    glibc_versions = [
        tuple(map(int, match))
        for match in re.findall(r"GLIBC_(\d+)\.(\d+)", versions)
    ]
    required_glibc = max(glibc_versions, default=(0, 0))
    if required_glibc > target.glibc_max:
        raise RuntimeError(
            f"SDL runtime requires GLIBC {required_glibc[0]}.{required_glibc[1]}, "
            f"above the {target.glibc_max[0]}.{target.glibc_max[1]} baseline"
        )

    symbols = _readelf(readelf, "--dyn-syms", "--wide", library=library)
    exported = set()
    for line in symbols.splitlines():
        parts = line.split()
        if len(parts) < 8 or not parts[0].endswith(":"):
            continue
        if parts[3] != "FUNC" or parts[6] in {"UND", "ABS"}:
            continue
        if parts[4] not in {"GLOBAL", "WEAK"} or parts[5] not in {"DEFAULT", "PROTECTED"}:
            continue
        name = parts[7].split("@", 1)[0]
        if name.startswith("SDL_"):
            exported.add(name)
    missing = REQUIRED_SYMBOLS - exported
    if missing:
        raise RuntimeError(f"SDL runtime is missing required public APIs: {sorted(missing)}")

    return {
        "architecture": "x86_64",
        "soname": soname.group(1),
        "needed": sorted(needed),
        "maxGlibc": f"{required_glibc[0]}.{required_glibc[1]}",
        "requiredSymbols": sorted(REQUIRED_SYMBOLS),
    }


def _check_build_config_header(config: Path) -> dict:
    if not config.is_file():
        raise RuntimeError(f"Generated SDL build configuration is missing: {config}")
    text = config.read_text(encoding="utf-8", errors="replace")
    enabled_macros = {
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
    for macro in enabled_macros:
        expected_value = r"\s+.+" if macro in DYNAMIC_FEATURE_MACROS else r"\s+1"
        if not re.search(rf"^#define {macro}{expected_value}\s*$", text, re.MULTILINE):
            raise RuntimeError(f"SDL feature is not enabled in the built configuration: {macro}")
    for macro in DISABLED_FEATURE_MACROS:
        if not re.search(rf"^#define {macro}\s+1\s*$", text, re.MULTILINE):
            raise RuntimeError(f"Unneeded SDL feature was not disabled: {macro}")
    for macro in ("SDL_DIALOG_DISABLED", "SDL_DIALOG_DUMMY", "SDL_RENDER_DISABLED"):
        if re.search(rf"^#define {macro}\s+1\s*$", text, re.MULTILINE):
            raise RuntimeError(f"Required SDL subsystem is unavailable in the built configuration: {macro}")
    if not re.search(r"^#define SDL_TRAY_DUMMY\s+1\s*$", text, re.MULTILINE):
        raise RuntimeError("SDL tray support was not reduced to its dummy implementation")
    return {
        "enabledSubsystems": ["VIDEO", "DIALOG", "RENDER"],
        "videoDrivers": ["WAYLAND", "X11"],
        "vulkan": True,
        "vulkanRenderer": True,
        "ime": True,
        "disabledSubsystems": sorted(
            name.removeprefix("SDL_").removesuffix("_DISABLED")
            for name in DISABLED_FEATURE_MACROS
        )
        + ["TRAY"],
    }


def _smoke_load(library: Path) -> str:
    runtime = ctypes.CDLL(str(library))
    runtime.SDL_GetVersion.argtypes = []
    runtime.SDL_GetVersion.restype = ctypes.c_int
    runtime.SDL_Init.argtypes = [ctypes.c_uint32]
    runtime.SDL_Init.restype = ctypes.c_bool
    runtime.SDL_Quit.argtypes = []
    runtime.SDL_Quit.restype = None
    runtime.SDL_GetNumVideoDrivers.argtypes = []
    runtime.SDL_GetNumVideoDrivers.restype = ctypes.c_int
    runtime.SDL_GetVideoDriver.argtypes = [ctypes.c_int]
    runtime.SDL_GetVideoDriver.restype = ctypes.c_char_p
    runtime.SDL_GetNumRenderDrivers.argtypes = []
    runtime.SDL_GetNumRenderDrivers.restype = ctypes.c_int
    runtime.SDL_GetRenderDriver.argtypes = [ctypes.c_int]
    runtime.SDL_GetRenderDriver.restype = ctypes.c_char_p
    version = runtime.SDL_GetVersion()
    major, remainder = divmod(version, 1_000_000)
    minor, micro = divmod(remainder, 1_000)
    if major != 3:
        raise RuntimeError(f"SDL_GetVersion returned an invalid SDL3 version: {version}")
    if not runtime.SDL_Init(0):
        raise RuntimeError("SDL_Init(0) failed")
    try:
        video = {runtime.SDL_GetVideoDriver(index) for index in range(runtime.SDL_GetNumVideoDrivers())}
        if not {b"x11", b"wayland"}.issubset(video):
            raise RuntimeError("SDL must register both X11 and Wayland video drivers")
        renderers = {runtime.SDL_GetRenderDriver(index) for index in range(runtime.SDL_GetNumRenderDrivers())}
        if b"vulkan" not in renderers:
            raise RuntimeError("SDL Vulkan renderer is not registered")
        return f"{major}.{minor}.{micro}"
    finally:
        runtime.SDL_Quit()


def verify_path(path: Path) -> dict:
    if not path.exists():
        raise RuntimeError(f"SDL verification input does not exist: {path}")
    library, temporary = _find_library(path)
    try:
        feature_config = load_build_config()
        report = _check_library(library)
        report["version"] = _smoke_load(library)
        report["features"] = {
            option: value
            for option, value in feature_config["cmakeOptions"].items()
            if option.startswith("SDL_")
        }
        report["smokeTest"] = "SDL_Init(0), SDL_GetVersion, X11, Wayland, Vulkan renderer registration, SDL_Quit passed"
        return report
    finally:
        if temporary is not None:
            shutil.rmtree(temporary, ignore_errors=True)
