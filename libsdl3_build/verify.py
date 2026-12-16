"""ABI, dependency, feature-profile, and load smoke checks."""

from __future__ import annotations

import ctypes
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from .config import TargetProfile, load_exported_symbols, load_profile
from .process import capture_cmd, require_executable

SYSTEM_LIBRARIES = {
    "libc.so.6",
    "libdl.so.2",
    "libgcc_s.so.1",
    "libm.so.6",
    "libpthread.so.0",
    "librt.so.1",
}

WINDOWS_SYSTEM_DLLS = {
    "advapi32.dll",
    "gdi32.dll",
    "imm32.dll",
    "kernel32.dll",
    "msvcrt.dll",
    "ole32.dll",
    "oleaut32.dll",
    "setupapi.dll",
    "shell32.dll",
    "user32.dll",
    "version.dll",
    "winmm.dll",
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


def _extract_zip(path: Path, destination: Path, expected_name: str) -> Path:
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
            raise RuntimeError(
                f"SDL package entry cannot be a directory: {info.filename}"
            )
        mode = info.external_attr >> 16
        if mode & 0o170000 == 0o120000:
            raise RuntimeError(
                f"SDL package entry cannot be a symlink: {info.filename}"
            )
        data = archive.read(info)
        if not data:
            raise RuntimeError(f"SDL package entry is empty: {info.filename}")
        output = destination / expected_name
        output.write_bytes(data)
        return output


def _find_library(path: Path, target: TargetProfile) -> tuple[Path, Path | None]:
    library_name = target.library
    if path.is_file() and path.suffix == ".zip":
        temporary = Path(tempfile.mkdtemp(prefix="libsdl3-verify-"))
        try:
            library = _extract_zip(path, temporary, library_name)
        except BaseException:
            shutil.rmtree(temporary, ignore_errors=True)
            raise
        return library, temporary
    if path.is_dir():
        for candidate in (
            path / library_name,
            path / target.library_dir / library_name,
        ):
            if candidate.is_file():
                return candidate, None
        raise RuntimeError(f"Could not locate {library_name} under {path}")
    if path.name == library_name and path.is_file():
        return path, None
    raise RuntimeError(
        f"Expected an SDL library, package ZIP, or install prefix: {path}"
    )


def _readelf(executable: str, *args: str, library: Path) -> str:
    return capture_cmd([executable, *args, library])


def _check_exported_symbols(exported: set[str], expected: set[str]) -> None:
    missing = expected - exported
    if missing:
        raise RuntimeError(
            f"SDL runtime is missing required public APIs: {sorted(missing)}"
        )
    unexpected = exported - expected
    if unexpected:
        raise RuntimeError(
            f"SDL runtime exports unexpected public APIs: {sorted(unexpected)}"
        )


def _check_elf_library(library: Path, target: TargetProfile) -> dict:
    readelf = require_executable("readelf")
    header = _readelf(readelf, "-hW", library=library)
    if "ELF64" not in header or "Advanced Micro Devices X86-64" not in header:
        raise RuntimeError("SDL runtime must be an ELF64 x86_64 shared library")
    if not re.search(r"Type:\s+DYN", header):
        raise RuntimeError("SDL runtime is not an ELF shared object")

    dynamic = _readelf(readelf, "-dW", library=library)
    soname = re.search(r"\(SONAME\).*\[(.*?)\]", dynamic)
    if soname is None or soname.group(1) != target.library:
        raise RuntimeError(f"SDL runtime must have SONAME {target.library}")
    if "(RPATH)" in dynamic or "(RUNPATH)" in dynamic:
        raise RuntimeError("SDL runtime must not contain RPATH or RUNPATH")
    needed = set(re.findall(r"\(NEEDED\).*\[(.*?)\]", dynamic))
    unexpected = needed - SYSTEM_LIBRARIES
    if unexpected:
        raise RuntimeError(
            f"Unexpected shared library dependencies: {sorted(unexpected)}"
        )

    versions = _readelf(readelf, "--version-info", "-W", library=library)
    glibc_versions = [
        tuple(map(int, match)) for match in re.findall(r"GLIBC_(\d+)\.(\d+)", versions)
    ]
    required_glibc = max(glibc_versions, default=(0, 0))
    if required_glibc > target.glibc_max:
        raise RuntimeError(
            f"SDL runtime requires GLIBC {required_glibc[0]}.{required_glibc[1]}, "
            f"above the {target.glibc_max[0]}.{target.glibc_max[1]} baseline"
        )

    expected = set(load_exported_symbols(target))
    symbols = _readelf(readelf, "--section-headers", "--dyn-syms", "--wide", library=library)
    executable_sections = set(
        re.findall(
            r"^\s*\[\s*(\d+)\]\s+\S+\s+\S+\s+(?:[0-9a-fA-F]+\s+){4}[A-Z]*X[A-Z]*\s+",
            symbols,
            re.MULTILINE,
        )
    )
    exported = set()
    default_exports = set()
    non_functions = set()
    version_nodes = set(
        re.findall(r"^\s*\S+: Rev:.*\bName: (\S+)", versions, re.MULTILINE)
    )
    for line in symbols.splitlines():
        parts = line.split()
        if len(parts) < 8 or not parts[0].endswith(":"):
            continue
        if parts[6] == "UND":
            continue
        if parts[4] not in {"GLOBAL", "WEAK", "UNIQUE"} or parts[5] not in {
            "DEFAULT",
            "PROTECTED",
        }:
            continue
        name, separator, version = parts[7].partition("@")
        if not name:
            continue
        if parts[3] == "FUNC" and parts[6] in executable_sections:
            exported.add(name)
            if not separator or version.startswith("@"):
                default_exports.add(name)
        elif not (
            parts[3] == "OBJECT"
            and parts[6] == "ABS"
            and int(parts[1], 16) == 0
            and parts[2] == "0"
            and name in version_nodes
        ):
            non_functions.add(name)
    _check_exported_symbols(exported, expected)
    missing_defaults = expected - default_exports
    if missing_defaults:
        raise RuntimeError(
            f"SDL runtime is missing default symbol versions for public APIs: {sorted(missing_defaults)}"
        )
    if non_functions:
        raise RuntimeError(
            f"SDL runtime exports unexpected non-function symbols: {sorted(non_functions)}"
        )

    return {
        "architecture": "x86_64",
        "soname": soname.group(1),
        "needed": sorted(needed),
        "maxGlibc": f"{required_glibc[0]}.{required_glibc[1]}",
        "requiredSymbols": sorted(expected),
        "exportedSymbolCount": len(exported),
    }


def _pe_function_exports(output: str) -> tuple[set[str], set[str]]:
    # COFF export names alone also include data, forwarders and empty slots.
    executable = []
    for section in re.findall(
        r"^  Section \{\n(.*?)^  \}", output, re.MULTILINE | re.DOTALL
    ):
        if "IMAGE_SCN_MEM_EXECUTE" not in section:
            continue
        fields = dict(
            re.findall(
                r"^    (VirtualSize|VirtualAddress): (0x\w+)$", section, re.MULTILINE
            )
        )
        start = int(fields["VirtualAddress"], 16)
        executable.append(range(start, start + int(fields["VirtualSize"], 16)))

    exports = re.findall(
        r"^Export \{\n  Ordinal: (\d+)\n  Name: ?([^\n]*)\n"
        r"(?:  RVA: (0x[0-9a-fA-F]+)$)?",
        output,
        re.MULTILINE,
    )
    ordinal_only = [
        ordinal for ordinal, name, rva in exports if not name and rva and int(rva, 16)
    ]
    if ordinal_only:
        raise RuntimeError(f"SDL runtime exports unnamed ordinals: {ordinal_only}")

    all_exports = {name for _, name, _ in exports if name}
    addresses = ((name, int(rva, 16)) for _, name, rva in exports if name and rva)
    function_exports = {
        name for name, address in addresses
        if address and any(address in section for section in executable)
    }
    return function_exports, all_exports


def _pe_version(library: Path) -> str:
    windres = require_executable("x86_64-w64-mingw32-windres")
    error = "Windows SDL DLL must contain a valid SDL3 FILEVERSION resource"
    try:
        resources = capture_cmd([windres, "-J", "coff", "-O", "rc", library])
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(error) from exc

    versions = set(
        re.findall(
            r"^[ \t]*FILEVERSION +(\d+), *(\d+), *(\d+), *\d+$",
            resources,
            re.MULTILINE,
        )
    )
    if len(versions) == 1:
        version = versions.pop()
        if version[0] == "3":
            return ".".join(version)
    raise RuntimeError(error)


def _check_pe_library(library: Path, target: TargetProfile | None = None) -> dict:
    target = target or load_profile("windows-x64")
    expected = set(load_exported_symbols(target))
    output = capture_cmd(
        [
            require_executable("llvm-readobj"),
            "--file-header",
            "--sections",
            "--coff-imports",
            "--coff-exports",
            library,
        ]
    )
    if not (
        re.search(
            r"^  Machine: IMAGE_FILE_MACHINE_AMD64 \(0x8664\)$", output, re.MULTILINE
        )
        and re.search(r"^  Magic: 0x20B$", output, re.MULTILINE)
        and re.search(r"^    IMAGE_FILE_DLL \(0x2000\)$", output, re.MULTILINE)
    ):
        raise RuntimeError("SDL runtime must be a PE32+ x86_64 DLL")

    # DelayImport entries contain nested Import records for individual functions.
    imports = re.findall(r"^(?:Delay)?Import \{\n  Name: (.*)$", output, re.MULTILINE)
    needed = {name.lower() for name in imports}
    unexpected = needed - WINDOWS_SYSTEM_DLLS
    if unexpected:
        raise RuntimeError(f"Unexpected Windows DLL dependencies: {sorted(unexpected)}")
    if "imm32.dll" not in needed:
        raise RuntimeError("Windows SDL must import imm32.dll for IME support")
    exported, all_exports = _pe_function_exports(output)
    _check_exported_symbols(exported, expected)
    non_executable = all_exports - exported
    if non_executable:
        raise RuntimeError(
            f"SDL runtime exports unexpected non-function symbols: {sorted(non_executable)}"
        )
    return {
        "architecture": "x86_64",
        "format": "PE32+",
        "needed": sorted(needed),
        "requiredSymbols": sorted(expected),
        "exportedSymbolCount": len(exported),
        "version": _pe_version(library),
    }


def _check_build_config_header(config: Path, target: TargetProfile) -> dict:
    if not config.is_file():
        raise RuntimeError(f"Generated SDL build configuration is missing: {config}")
    text = config.read_text(encoding="utf-8", errors="replace")
    enabled_macros: set[str] = set()
    disabled_macros = set(DISABLED_FEATURE_MACROS)
    forbidden_macros = {
        "SDL_VIDEO_DISABLED",
        "SDL_DIALOG_DISABLED",
        "SDL_DIALOG_DUMMY",
    }
    enabled_macros.update({"SDL_DISABLE_MMX", "SDL_DISABLE_AVX512F"})
    if target.system == "windows":
        enabled_macros.add("SDL_VIDEO_DRIVER_WINDOWS")
        disabled_macros.add("SDL_RENDER_DISABLED")
        forbidden_macros.update(
            {
                "HAVE_XINPUT_H",
                "SDL_DISABLE_WINDOWS_IME",
                "SDL_VIDEO_RENDER_D3D",
                "SDL_VIDEO_RENDER_D3D11",
                "SDL_VIDEO_RENDER_D3D12",
                "SDL_VIDEO_VULKAN",
                "SDL_VIDEO_RENDER_VULKAN",
            }
        )
    else:
        enabled_macros.update(DYNAMIC_FEATURE_MACROS)
        enabled_macros.update(
            {
                "SDL_VIDEO_DRIVER_WAYLAND",
                "SDL_VIDEO_DRIVER_X11",
                "SDL_VIDEO_VULKAN",
                "SDL_VIDEO_RENDER_VULKAN",
                "SDL_USE_IME",
                "HAVE_DBUS_DBUS_H",
                "HAVE_IBUS_IBUS_H",
                "SDL_VIDEO_DRIVER_X11_XCURSOR",
                "SDL_VIDEO_DRIVER_X11_XINPUT2",
                "SDL_VIDEO_DRIVER_X11_XRANDR",
            }
        )
        forbidden_macros.update({"SDL_RENDER_DISABLED", "HAVE_FRIBIDI_H", "HAVE_LIBTHAI_H"})
    for macro in enabled_macros:
        expected_value = r"\s+.+" if macro in DYNAMIC_FEATURE_MACROS else r"\s+1"
        if not re.search(rf"^#define {macro}{expected_value}\s*$", text, re.MULTILINE):
            raise RuntimeError(
                f"SDL feature is not enabled in the built configuration: {macro}"
            )
    for macro in disabled_macros:
        if not re.search(rf"^#define {macro}\s+1\s*$", text, re.MULTILINE):
            raise RuntimeError(f"Unneeded SDL feature was not disabled: {macro}")
    for macro in forbidden_macros:
        if re.search(rf"^#define {macro}\b", text, re.MULTILINE):
            raise RuntimeError(
                f"Required SDL subsystem is unavailable in the built configuration: {macro}"
            )
    if not re.search(r"^#define SDL_TRAY_DUMMY\s+1\s*$", text, re.MULTILINE):
        raise RuntimeError(
            "SDL tray support was not reduced to its dummy implementation"
        )
    return {
        "enabledSubsystems": ["VIDEO", "DIALOG"]
        if target.system == "windows"
        else ["VIDEO", "DIALOG", "RENDER"],
        "videoDrivers": ["WINDOWS"]
        if target.system == "windows"
        else ["WAYLAND", "X11"],
        "vulkan": bool(
            re.search(r"^#define SDL_VIDEO_VULKAN\s+1\s*$", text, re.MULTILINE)
        ),
        "vulkanRenderer": bool(
            re.search(r"^#define SDL_VIDEO_RENDER_VULKAN\s+1\s*$", text, re.MULTILINE)
        ),
        "ime": True,
        "disabledSubsystems": sorted(
            name.removeprefix("SDL_").removesuffix("_DISABLED")
            for name in disabled_macros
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
        raise RuntimeError(
            f"SDL_GetVersion returned an invalid SDL3 version: {version}"
        )
    if not runtime.SDL_Init(0):
        raise RuntimeError("SDL_Init(0) failed")
    try:
        video = {
            runtime.SDL_GetVideoDriver(index)
            for index in range(runtime.SDL_GetNumVideoDrivers())
        }
        if not {b"x11", b"wayland"}.issubset(video):
            raise RuntimeError("SDL must register both X11 and Wayland video drivers")
        renderers = {
            runtime.SDL_GetRenderDriver(index)
            for index in range(runtime.SDL_GetNumRenderDrivers())
        }
        if b"vulkan" not in renderers:
            raise RuntimeError("SDL Vulkan renderer is not registered")
        return f"{major}.{minor}.{micro}"
    finally:
        runtime.SDL_Quit()


def verify_path(path: Path, target: TargetProfile) -> dict:
    if not path.exists():
        raise RuntimeError(f"SDL verification input does not exist: {path}")
    library, temporary = _find_library(path, target)
    try:
        if target.system == "windows":
            report = _check_pe_library(library, target)
        else:
            report = _check_elf_library(library, target)
            report["version"] = _smoke_load(library)
            report["smokeTest"] = (
                "SDL_Init(0), SDL_GetVersion, X11, Wayland, Vulkan renderer registration, SDL_Quit passed"
            )
        report["target"] = target.name
        return report
    finally:
        if temporary is not None:
            shutil.rmtree(temporary, ignore_errors=True)
