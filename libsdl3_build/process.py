"""Subprocess execution with locale-safe capture and container checks."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path

from . import ROOT


def in_build_container() -> bool:
    """Return whether this process runs in the project's build container."""
    return os.environ.get("LIBSDL3_BUILD_CONTAINER") == "1"


def require_build_container() -> None:
    """Require the project container before preparing or compiling a target."""
    if not in_build_container():
        raise RuntimeError("Target compilation requires the project's build container")


def _c_locale_env(env: dict[str, str] | None) -> dict[str, str]:
    merged = (os.environ if env is None else env).copy()
    merged["LC_ALL"] = "C"
    merged.setdefault("LANG", "C")
    return merged


def run_cmd(
    arguments: list[str | Path], *, cwd: Path = ROOT, env: dict[str, str] | None = None
) -> None:
    command = [str(item) for item in arguments]
    print("+ " + shlex.join(command), flush=True)
    subprocess.run(command, cwd=cwd, env=env, check=True)


def capture_cmd(
    arguments: list[str | Path], *, cwd: Path = ROOT, env: dict[str, str] | None = None
) -> str:
    command = [str(item) for item in arguments]
    return subprocess.check_output(
        command, cwd=cwd, env=_c_locale_env(env), text=True
    ).strip()


def require_executable(name: str) -> str:
    executable = shutil.which(name)
    if executable is None:
        raise RuntimeError(f"Required build tool is missing: {name}")
    return executable
