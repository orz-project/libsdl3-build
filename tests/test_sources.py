from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from libsdl3_build import sources
from libsdl3_build.config import SdlSource


class SourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repository = self.root / "upstream"
        self.repository.mkdir()
        self.cache = self.root / "cache"
        self.git("init", "--quiet")
        self.git("config", "user.name", "SDL fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.first_commit = self.commit_version("3.8.9", "2025-01-02T03:04:05+00:00")
        self.git("tag", "release-3.8.9")
        self.spec = SdlSource(
            repository=str(self.repository),
            tag="release-3.8.9",
            version="3.8.9",
            commit=self.first_commit,
            date="2025-01-02T03:04:05+00:00",
        )

    def git(self, *arguments, env=None):
        result = subprocess.run(
            ["git", "-C", str(self.repository), *arguments],
            check=True,
            text=True,
            capture_output=True,
            env=env,
        )
        return result.stdout.strip()

    def commit_version(self, version, date):
        header = self.repository / "include" / "SDL3" / "SDL_version.h"
        header.parent.mkdir(parents=True, exist_ok=True)
        major, minor, micro = version.split(".")
        header.write_text(
            f"#define SDL_MAJOR_VERSION {major}\n"
            f"#define SDL_MINOR_VERSION {minor}\n"
            f"#define SDL_MICRO_VERSION {micro}\n",
            encoding="utf-8",
        )
        self.git("add", ".")
        environment = os.environ.copy()
        environment.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        self.git("commit", "--quiet", "-m", version, env=environment)
        return self.git("rev-parse", "HEAD")

    def test_snapshot_selects_latest_numeric_stable_sdl3_tag_and_peels_annotation(self):
        self.git("tag", "release-3.9.22")
        latest = self.commit_version("3.10.0", "2025-02-03T04:05:06+00:00")
        self.git("tag", "-a", "release-3.10.0", "-m", "Annotated release")
        tag_object = self.git("rev-parse", "release-3.10.0")
        self.assertNotEqual(tag_object, latest)
        self.git("tag", "release-3.8.100")
        self.git("tag", "release-3.999.999-preview")
        self.git("tag", "release-2.999.999")
        self.git("tag", "release-4.0.0")
        self.git("tag", "preview-3.999.999")

        with patch.object(sources, "load_source", return_value=self.spec):
            snapshot = sources.resolve_snapshot(cache_root=self.cache)

        self.assertEqual(
            snapshot,
            {
                "tag": "release-3.10.0",
                "version": "3.10.0",
                "revision": 1,
                "commit": latest,
                "date": self.git("show", "-s", "--format=%cI", latest),
            },
        )

    def test_snapshot_rejects_remote_without_a_stable_sdl3_release(self):
        self.git("tag", "--delete", "release-3.8.9")
        self.git("tag", "release-3.99.0-preview")
        self.git("tag", "release-4.0.0")
        with (
            patch.object(sources, "load_source", return_value=self.spec),
            self.assertRaises(RuntimeError),
        ):
            sources.resolve_snapshot(cache_root=self.cache)

    def test_fetch_uses_pinned_sha_after_release_tag_moves(self):
        self.commit_version("3.8.10", "2025-02-03T04:05:06+00:00")
        self.git("tag", "--force", "release-3.8.9")

        fetched = sources.fetch_source(self.spec, cache_root=self.cache)

        actual = subprocess.run(
            ["git", "-C", str(fetched), "rev-parse", "HEAD"],
            check=True,
            text=True,
            capture_output=True,
        ).stdout.strip()
        self.assertEqual(actual, self.first_commit)
        self.assertIn("SDL_MICRO_VERSION 9", (fetched / "include/SDL3/SDL_version.h").read_text())
        self.assertEqual(sources.fetch_source(self.spec, cache_root=self.cache), fetched)

    def test_fetch_recovers_modified_deleted_corrupt_or_polluted_cached_sources(self):
        for damage in ("modified", "deleted", "invalid-git-head", "untracked", "ignored"):
            with self.subTest(damage=damage):
                cache = self.cache / damage
                fetched = sources.fetch_source(self.spec, cache_root=cache)
                header = fetched / "include/SDL3/SDL_version.h"
                original_header = header.read_bytes()
                marker = fetched / "stale-cache-marker"
                marker.touch()
                if damage == "modified":
                    header.write_text("modified tracked source", encoding="utf-8")
                elif damage == "deleted":
                    header.unlink()
                elif damage == "invalid-git-head":
                    (fetched / ".git/HEAD").write_text("invalid HEAD", encoding="utf-8")
                elif damage == "ignored":
                    (fetched / ".git/info/exclude").write_text(marker.name + "\n", encoding="utf-8")

                recovered = sources.fetch_source(self.spec, cache_root=cache)

                self.assertEqual(recovered, fetched)
                self.assertEqual(header.read_bytes(), original_header)
                self.assertFalse(marker.exists())
                self.assertEqual(list((cache / "sources").glob(".SDL-*")), [])

    def test_override_reads_version_and_date_from_requested_commit_without_writing_lock(self):
        commit = self.commit_version("3.11.7", "2025-03-04T05:06:07+00:00")
        dependency = self.root / "dependencies.json"
        locked = {"sdl": self.spec.__dict__}
        dependency.write_text(json.dumps(locked), encoding="utf-8")
        before = dependency.read_bytes()

        with patch.object(sources, "ROOT", self.root):
            override = sources.resolve_commit(
                commit.upper(), source_spec=self.spec, cache_root=self.cache
            )

        self.assertEqual(
            override,
            replace(
                self.spec,
                tag=None,
                revision=1,
                version="3.11.7",
                commit=commit,
                date=self.git("show", "-s", "--format=%cI", commit),
            ),
        )
        self.assertEqual(dependency.read_bytes(), before)
        self.assertEqual(self.spec.commit, self.first_commit)

    def test_override_resolves_branch_tag_and_head_and_peels_annotated_tag(self):
        commit = self.commit_version("3.11.7", "2025-03-04T05:06:07+00:00")
        self.git("branch", "next")
        self.git("tag", "-a", "preview", "-m", "Annotated preview")
        for reference in ("next", "refs/heads/next", "preview", "refs/tags/preview", "HEAD"):
            with self.subTest(reference=reference):
                override = sources.resolve_commit(
                    reference, source_spec=self.spec, cache_root=self.cache
                )
                self.assertEqual(override.commit, commit)
                self.assertEqual(override.version, "3.11.7")
                self.assertIsNone(override.tag)
                self.assertEqual(override.artifact_id, f"3.11.7-{commit[:12]}")

    def test_override_rejects_invalid_reference_before_fetch(self):
        with patch.object(sources, "fetch_source") as fetch:
            for commit in ("", "--all", "--upload-pack=evil", "next~1", "bad ref", "refs/heads/*", "next\n"):
                with self.subTest(commit=commit), self.assertRaises(ValueError):
                    sources.resolve_commit(
                        commit, source_spec=self.spec, cache_root=self.cache
                    )
            fetch.assert_not_called()

    def test_override_rejects_missing_or_ambiguous_reference_without_fetching(self):
        self.git("branch", "ambiguous")
        self.git("tag", "ambiguous")
        for reference in ("missing", "ambiguous", "a" * 12):
            with (
                self.subTest(reference=reference),
                patch.object(sources, "fetch_source") as fetch,
                self.assertRaisesRegex(ValueError, "Could not resolve a unique SDL commit"),
            ):
                sources.resolve_commit(reference, source_spec=self.spec, cache_root=self.cache)
            fetch.assert_not_called()

    def test_override_rejects_a_commit_containing_another_sdl_major_version(self):
        commit = self.commit_version("4.0.1", "2025-03-04T05:06:07+00:00")
        with self.assertRaises(ValueError):
            sources.resolve_commit(commit, source_spec=self.spec, cache_root=self.cache)

    def test_write_snapshot_updates_all_release_fields_and_keeps_repository(self):
        dependency = self.root / "dependencies.json"
        dependency.write_text(json.dumps({"sdl": self.spec.__dict__}), encoding="utf-8")
        snapshot = {
            "tag": "release-3.10.0",
            "version": "3.10.0",
            "revision": 1,
            "commit": "c" * 40,
            "date": "2025-04-05T06:07:08+00:00",
        }

        with patch.object(sources, "ROOT", self.root):
            sources.write_snapshot(snapshot)

        self.assertEqual(
            json.loads(dependency.read_text(encoding="utf-8")),
            {"sdl": {"repository": str(self.repository), **snapshot}},
        )

    def test_snapshot_preserves_revision_when_version_is_unchanged_and_resets_when_bumped(self):
        same_spec = replace(self.spec, revision=4)
        with patch.object(sources, "load_source", return_value=same_spec):
            unchanged = sources.resolve_snapshot(cache_root=self.cache)
        self.assertEqual(unchanged["revision"], 4)

        self.commit_version("3.9.0", "2025-02-03T04:05:06+00:00")
        self.git("tag", "release-3.9.0")
        with patch.object(sources, "load_source", return_value=same_spec):
            bumped = sources.resolve_snapshot(cache_root=self.cache)
        self.assertEqual(bumped["version"], "3.9.0")
        self.assertEqual(bumped["revision"], 1)

    def test_failed_snapshot_replacement_preserves_lock_and_removes_temporary_file(self):
        dependency = self.root / "dependencies.json"
        dependency.write_text(json.dumps({"sdl": self.spec.__dict__}), encoding="utf-8")
        before = dependency.read_bytes()
        snapshot = {
            "tag": "release-3.10.0",
            "version": "3.10.0",
            "commit": "c" * 40,
            "date": "2025-04-05T06:07:08+00:00",
        }
        with (
            patch.object(sources, "ROOT", self.root),
            patch.object(Path, "replace", side_effect=OSError("Fixture replace failure")),
            self.assertRaises(OSError),
        ):
            sources.write_snapshot(snapshot)
        self.assertEqual(dependency.read_bytes(), before)
        self.assertEqual(list(self.root.glob(".dependencies-*")), [])


if __name__ == "__main__":
    unittest.main()
