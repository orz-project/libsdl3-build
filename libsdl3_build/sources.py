"""Pinned SDL source fetching and updates to the latest SDL3 release tag."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path

from . import ROOT
from .config import SdlSource, load_source
from .locks import cache_lock
from .process import capture_cmd, require_executable, run_cmd


def fetch_source(
    spec: SdlSource | None = None, cache_root: Path = ROOT / ".cache"
) -> Path:
    spec = spec or load_source()
    require_executable("git")
    source = cache_root / "sources" / f"SDL-{spec.commit}"
    with cache_lock(cache_root, "source", f"sdl-{spec.commit}"):
        if source.is_dir():
            try:
                actual = capture_cmd(["git", "-C", source, "rev-parse", "HEAD"])
                changes = capture_cmd(
                    [
                        "git",
                        "-C",
                        source,
                        "status",
                        "--porcelain",
                        "--untracked-files=all",
                        "--ignored",
                    ]
                )
                if actual == spec.commit and not changes:
                    return source
            except (subprocess.CalledProcessError, OSError):
                pass
            shutil.rmtree(source)

        source.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=".SDL-", dir=source.parent))
        try:
            run_cmd(["git", "init", "--quiet", temporary])
            run_cmd(
                [
                    "git",
                    "-C",
                    temporary,
                    "fetch",
                    "--quiet",
                    "--no-tags",
                    "--depth=1",
                    spec.repository,
                    spec.commit,
                ]
            )
            run_cmd(["git", "-C", temporary, "checkout", "--quiet", "--detach", "FETCH_HEAD"])
            actual = capture_cmd(["git", "-C", temporary, "rev-parse", "HEAD"])
            if actual != spec.commit:
                raise RuntimeError(f"SDL fetch resolved to {actual}, expected {spec.commit}")
            temporary.replace(source)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
    return source


def read_source_version(source: Path) -> str:
    header = source / "include" / "SDL3" / "SDL_version.h"
    text = header.read_text(encoding="utf-8")
    parts = []
    for component in ("MAJOR", "MINOR", "MICRO"):
        match = re.search(rf"^#define\s+SDL_{component}_VERSION\s+(\d+)\s*$", text, re.MULTILINE)
        if match is None:
            raise RuntimeError(f"Could not read SDL {component.lower()} version from {header}")
        parts.append(int(match.group(1)))
    if parts[0] != 3:
        raise ValueError("The selected commit must contain SDL3 sources")
    return ".".join(map(str, parts))


def resolve_commit(
    commit: str,
    source_spec: SdlSource | None = None,
    cache_root: Path = ROOT / ".cache",
) -> SdlSource:
    spec = source_spec or load_source()
    if re.fullmatch(r"[0-9a-fA-F]{40}", commit):
        resolved = commit.lower()
    else:
        require_executable("git")
        if not commit or commit.startswith("-") or subprocess.run(
            ["git", "check-ref-format", "--allow-onelevel", commit],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode:
            raise ValueError("--sdl-commit must be a full Git SHA or a valid branch or tag reference")
        if commit == "HEAD" or commit.startswith("refs/"):
            references = [commit]
        else:
            references = [f"refs/heads/{commit}", f"refs/tags/{commit}"]
        patterns = [pattern for ref in references for pattern in (ref, f"{ref}^{{}}")]
        fetched = capture_cmd(["git", "ls-remote", "--", spec.repository, *patterns])
        remote = dict(line.split("\t", 1)[::-1] for line in fetched.splitlines())
        matches = [remote.get(f"{ref}^{{}}") or remote[ref] for ref in references if ref in remote]
        if len(matches) != 1 or not re.fullmatch(r"[0-9a-f]{40}", matches[0]):
            raise ValueError(f"Could not resolve a unique SDL commit for {commit!r}")
        resolved = matches[0]
    spec = replace(spec, tag=None, revision=1, commit=resolved)
    source = fetch_source(spec, cache_root)
    version = read_source_version(source)
    date = capture_cmd(["git", "-C", source, "show", "-s", "--format=%cI", spec.commit])
    return replace(spec, version=version, date=date)


def resolve_snapshot(cache_root: Path = ROOT / ".cache") -> dict:
    spec = load_source()
    require_executable("git")
    fetched = capture_cmd(
        ["git", "ls-remote", "--tags", spec.repository, "refs/tags/release-3.*"]
    )
    references = dict(line.split("\t", 1)[::-1] for line in fetched.splitlines())
    releases = {}
    for reference in references:
        match = re.fullmatch(r"refs/tags/release-(3)\.(\d+)\.(\d+)", reference)
        if match is not None:
            releases[tuple(map(int, match.groups()))] = reference
    if not releases:
        raise RuntimeError("Could not find any SDL3 release tags")
    release = releases[max(releases)]
    commit = references.get(f"{release}^{{}}") or references[release]
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise RuntimeError(f"Could not resolve SDL release tag {release}")
    tag = release.removeprefix("refs/tags/")
    version = tag.removeprefix("release-")
    updated = replace(spec, tag=tag, version=version, commit=commit)
    source = fetch_source(updated, cache_root)
    if read_source_version(source) != version:
        raise RuntimeError(f"SDL source version does not match release tag {tag}")
    date = capture_cmd(["git", "-C", source, "show", "-s", "--format=%cI", commit])
    revision = 1 if (version != spec.version or tag != spec.tag) else spec.revision
    return {
        "tag": tag,
        "version": version,
        "revision": revision,
        "commit": commit,
        "date": date,
    }


def write_snapshot(snapshot: dict) -> None:
    path = ROOT / "dependencies.json"
    with cache_lock(ROOT / ".cache", "snapshot", "dependencies"):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["sdl"].update(snapshot)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                prefix=".dependencies-",
                suffix=".json",
                dir=ROOT,
                delete=False,
            ) as output:
                temporary = Path(output.name)
                json.dump(data, output, indent=4)
                output.write("\n")
            temporary.chmod(path.stat().st_mode & 0o777)
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
