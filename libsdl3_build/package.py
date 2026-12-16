"""Deterministic runtime-only ZIP packaging."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path

from . import ROOT
from .config import SdlSource, TargetProfile, load_profile
from .locks import distribution_lock
from .verify import verify_path


def _zip_entry(archive: zipfile.ZipFile, path: Path, relative: Path) -> None:
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"SDL package entries must be regular files: {path}")
    info = zipfile.ZipInfo(relative.as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | (path.stat().st_mode & 0o777)) << 16
    archive.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)


def _promote_package(temporary: Path, artifact: Path) -> None:
    dist = artifact.parent
    with (
        distribution_lock(dist),
        tempfile.TemporaryDirectory(prefix=".transaction-", dir=dist) as transaction,
    ):
        transaction_root = Path(transaction)
        incoming = transaction_root / "incoming"
        previous = transaction_root / "previous"
        incoming.mkdir()
        previous.mkdir()
        shutil.copyfile(temporary, incoming / artifact.name)
        existing = sorted(dist.glob("libsdl3-*-*-x64.zip"))
        if any(path.is_symlink() or not path.is_file() for path in existing):
            raise RuntimeError("Existing SDL delivery ZIPs must be regular files")
        sums = {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in existing
        }
        sums[artifact.name] = hashlib.sha256((incoming / artifact.name).read_bytes()).hexdigest()
        (incoming / "SHA256SUMS").write_text(
            "".join(f"{digest}  {name}\n" for name, digest in sorted(sums.items())),
            encoding="utf-8",
        )
        names = (artifact.name, "SHA256SUMS")
        original = set()
        for name in names:
            destination = dist / name
            if destination.is_symlink() or (destination.exists() and not destination.is_file()):
                raise RuntimeError(f"SDL delivery output must be a regular file: {destination}")
            if destination.is_file():
                shutil.copyfile(destination, previous / name)
                original.add(name)
        changed = []
        try:
            for name in names:
                (incoming / name).replace(dist / name)
                changed.append(name)
        except BaseException:
            for name in reversed(changed):
                if name in original:
                    (previous / name).replace(dist / name)
                else:
                    (dist / name).unlink(missing_ok=True)
            raise


def _expected_zip_name(artifact_id: str, target: str) -> str:
    return f"libsdl3-{artifact_id}-{target}.zip"


def package_target(
    prefix: Path, spec: SdlSource, target: TargetProfile | None = None
) -> tuple[Path, dict]:
    target = target or load_profile()
    installed = prefix / target.library_dir / target.library
    if not installed.exists():
        raise RuntimeError(
            f"Expected shared library {target.library} under {prefix / target.library_dir}"
        )
    resolved = installed.resolve()
    if not resolved.is_file() or resolved.stat().st_size <= 0:
        raise RuntimeError(f"Expected nonempty regular shared library at {resolved}")

    stage = Path(tempfile.mkdtemp(prefix=".libsdl3-package-", dir=ROOT / "build"))
    payload = stage / "payload"
    try:
        payload.mkdir()
        runtime_file = payload / target.library
        shutil.copyfile(resolved, runtime_file)
        os.chmod(runtime_file, 0o755)

        dist = ROOT / "dist"
        dist.mkdir(parents=True, exist_ok=True)
        artifact = dist / _expected_zip_name(spec.artifact_id, target.name)
        temporary = stage / "package.zip"
        with zipfile.ZipFile(temporary, "w") as archive:
            _zip_entry(archive, runtime_file, Path(target.library))
        report = verify_path(temporary, target)
        if report["version"] != spec.version:
            raise RuntimeError(f"Packaged SDL version {report['version']} does not match {spec.version}")
        _promote_package(temporary, artifact)
        return artifact, report
    finally:
        shutil.rmtree(stage, ignore_errors=True)
