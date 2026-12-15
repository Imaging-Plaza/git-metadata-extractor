"""The ontology release pin: checksums, the cache, and patch application."""

# Runs under `python -m unittest discover -s tests/dev` before any dependency is installed.
# ruff: noqa: INP001, PT009

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "v2" / "prepare_ontology.py"

_spec = importlib.util.spec_from_file_location("prepare_ontology", SCRIPT)
prepare_ontology = importlib.util.module_from_spec(_spec)
sys.modules["prepare_ontology"] = prepare_ontology
_spec.loader.exec_module(prepare_ontology)

PATCHED = "ontology-shapes-raw.ttl"
PATCH = """\
diff --git a/src/ontology/ontology-shapes-raw.ttl b/src/ontology/ontology-shapes-raw.ttl
--- a/src/ontology/ontology-shapes-raw.ttl
+++ b/src/ontology/ontology-shapes-raw.ttl
@@ -1,3 +1,4 @@
 first
+patched
 second
 third
"""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class PrepareOntologyTests(unittest.TestCase):
    def setUp(self) -> None:
        # Inside the repository on purpose: `git apply` behaves differently in
        # a subdirectory of a repository, which is where vendor/ really is.
        scratch_parent = REPO_ROOT / ".cache"
        scratch_parent.mkdir(exist_ok=True)
        scratch = tempfile.TemporaryDirectory(dir=scratch_parent)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.assets = {
            name: f"first\nsecond\nthird\n# {name}\n".encode()
            for name in prepare_ontology.RELEASE_FILES
        }
        self.lock = {
            "repository": "https://example.invalid/ontology",
            "version": "9.9.9",
            "tag": "v9.9.9",
            "files": {name: _sha(data) for name, data in self.assets.items()},
        }
        lock_file = self.root / "ontology.lock.json"
        lock_file.write_text(json.dumps(self.lock), encoding="utf-8")
        patch_dir = self.root / "patches"
        patch_dir.mkdir()
        (patch_dir / "01-test.patch").write_bytes(PATCH.encode())

        vendor = self.root / "vendor" / "open-pulse-ontology"
        originals = {
            name: getattr(prepare_ontology, name)
            for name in (
                "LOCK_FILE",
                "VENDOR_DIR",
                "PATCH_DIR",
                "ONTOLOGY_DIR",
                "RELEASE_CACHE",
                "_download",
            )
        }
        self.addCleanup(
            lambda: [setattr(prepare_ontology, k, v) for k, v in originals.items()],
        )
        prepare_ontology.LOCK_FILE = lock_file
        prepare_ontology.VENDOR_DIR = vendor
        prepare_ontology.PATCH_DIR = patch_dir
        prepare_ontology.ONTOLOGY_DIR = vendor / "src" / "ontology"
        prepare_ontology.RELEASE_CACHE = vendor / "releases"
        self.downloads: list[str] = []
        prepare_ontology._download = self._serve  # noqa: SLF001
        self.ontology_dir = vendor / "src" / "ontology"

    def _serve(self, url: str) -> bytes:
        self.downloads.append(url)
        return self.assets[url.rsplit("/", maxsplit=1)[-1]]

    def _run(self, *, check_only: bool = False) -> tuple[int | None, str]:
        out, err = io.StringIO(), io.StringIO()
        code: int | None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = prepare_ontology.prepare(check_only=check_only)
            except SystemExit as exit_:
                code = exit_.code
        return code, out.getvalue() + err.getvalue()

    def _cached(self, lock, *, fetch):
        return prepare_ontology.cached_release(lock, fetch=fetch, download=self._serve)

    def test_prepare_fetches_verifies_and_patches(self) -> None:
        code, output = self._run()
        self.assertEqual(code, 0, output)
        self.assertEqual(len(self.downloads), len(self.assets))
        self.assertTrue(
            all("/releases/download/v9.9.9/" in url for url in self.downloads),
        )
        patched = (self.ontology_dir / PATCHED).read_text(encoding="utf-8")
        self.assertIn("patched\n", patched)
        self.assertEqual(
            {path.name for path in self.ontology_dir.iterdir()},
            set(self.assets),
        )
        self.assertEqual(self._run(check_only=True)[0], 0)

    def test_second_run_needs_no_network_and_resets_edits(self) -> None:
        self._run()
        self.downloads.clear()
        target = self.ontology_dir / PATCHED
        target.write_text("edited by hand\n", encoding="utf-8")
        code, output = self._run(check_only=True)
        self.assertEqual(code, 1)
        self.assertIn(PATCHED, output)
        self.assertEqual(self._run()[0], 0)
        self.assertEqual(self.downloads, [])
        self.assertIn("patched\n", target.read_text(encoding="utf-8"))

    def test_a_changed_release_asset_is_refused(self) -> None:
        self.assets[PATCHED] = b"re-uploaded under the same tag\n"
        code, output = self._run()
        self.assertEqual(code, 1)
        self.assertIn("release asset changed", output)
        self.assertFalse((self.ontology_dir / PATCHED).exists())

    def test_check_downloads_nothing(self) -> None:
        code, output = self._run(check_only=True)
        self.assertEqual(code, 1)
        self.assertIn("not downloaded", output)
        self.assertEqual(self.downloads, [])

    def test_a_patch_that_no_longer_applies_fails(self) -> None:
        self.assets[PATCHED] = b"entirely\ndifferent\n"
        self.lock["files"][PATCHED] = _sha(self.assets[PATCHED])
        prepare_ontology.LOCK_FILE.write_text(json.dumps(self.lock), encoding="utf-8")
        code, output = self._run()
        self.assertEqual(code, 1)
        self.assertIn("does not apply", output)

    def test_lock_must_cover_exactly_the_files_read(self) -> None:
        del self.lock["files"][PATCHED]
        prepare_ontology.LOCK_FILE.write_text(json.dumps(self.lock), encoding="utf-8")
        code, output = self._run()
        self.assertEqual(code, 1)
        self.assertIn("exactly the files", output)

    def test_stale_cache_is_refetched_after_the_lock_moves(self) -> None:
        self.assertIsNotNone(self._cached(self.lock, fetch=True))
        self.assets[PATCHED] = b"first\nsecond\nthird\n# a newer build\n"
        self.lock["files"][PATCHED] = _sha(self.assets[PATCHED])
        self.assertIsNone(self._cached(self.lock, fetch=False))
        cache = self._cached(self.lock, fetch=True)
        self.assertEqual((cache / PATCHED).read_bytes(), self.assets[PATCHED])


class CommittedLockTests(unittest.TestCase):
    def test_committed_lock_is_well_formed(self) -> None:
        lock = prepare_ontology.read_lock(REPO_ROOT / "config" / "ontology.lock.json")
        self.assertEqual(lock["tag"], f"v{lock['version']}")
        self.assertTrue(lock["repository"].startswith("https://github.com/"))
        for digest in lock["files"].values():
            self.assertRegex(digest, r"^[0-9a-f]{64}$")

    def test_no_submodule_is_recorded(self) -> None:
        self.assertFalse((REPO_ROOT / ".gitmodules").exists())
        tree = subprocess.run(
            ["git", "ls-files", "--stage", "vendor"],  # noqa: S607
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(tree.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
