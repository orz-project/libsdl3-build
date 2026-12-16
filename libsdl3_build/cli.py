"""Command-line entry point for libsdl3_build."""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
from pathlib import Path

from . import ROOT
from .builder import (
    build_container_image,
    build_target,
    run_container_command,
    run_in_container,
)
from .config import load_profile, load_source
from .process import in_build_container
from .sources import resolve_snapshot, write_snapshot
from .verify import verify_path


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m libsdl3_build")
    commands = parser.add_subparsers(dest="command", required=True)

    build = commands.add_parser("build", help="Build and package SDL3 for one target")
    build.add_argument("--target", choices=("linux-x64", "windows-x64"), default="linux-x64")
    build.add_argument("--sdl-commit", help="Build an SDL commit SHA, branch or tag instead of dependencies.json")

    commands.add_parser("container-image", help="Build or reuse the Ubuntu 26.04 build image")

    verify = commands.add_parser("verify", help="Verify an SDL3 distribution package")
    verify.add_argument("--target", choices=("linux-x64", "windows-x64"), default="linux-x64")
    verify.add_argument("--path", type=Path, required=True)

    update = commands.add_parser("update", help="Update dependencies.json to the latest SDL3 release tag")
    update.add_argument("--write", action="store_true", help="Write the latest release snapshot")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "build":
        if platform.system() != "Linux":
            parser.error("Use a Linux host to build SDL3")
        if not in_build_container():
            run_in_container(target_name=args.target, sdl_commit=args.sdl_commit)
            return 0
        receipt = build_target(target_name=args.target, sdl_commit=args.sdl_commit)
        print(json.dumps(receipt, indent=4))
        return 0

    if args.command == "container-image":
        if in_build_container():
            parser.error("container-image must be run on the host")
        print(build_container_image())
        return 0

    if args.command == "verify":
        path = args.path if args.path.is_absolute() else ROOT / args.path
        if not in_build_container():
            resolved = path.resolve()
            if not resolved.is_relative_to(ROOT.resolve()):
                parser.error("--path must be inside the project directory for container verification")
            relative = str(resolved.relative_to(ROOT.resolve()))
            run_container_command(["verify", "--target", args.target, "--path", relative])
            return 0
        report = verify_path(path, load_profile(args.target))
        print(json.dumps(report, indent=4))
        return 0

    if args.command == "update":
        current = load_source()
        snapshot = resolve_snapshot()
        changed = any(getattr(current, field) != value for field, value in snapshot.items())
        result = {**snapshot, "changed": changed, "written": args.write}
        if args.write:
            write_snapshot(snapshot)
        print(json.dumps(result, indent=4))
        return 0

    return 1


def entrypoint() -> int:
    try:
        return main()
    except (OSError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
