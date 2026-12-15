# ruff: noqa: INP001, S603, S607
"""Bring `vendor/open-pulse-ontology` to the state the generator expects.

The ontology is a **published release**, not a checkout:
`config/ontology.lock.json` names the open-pulse-ontology version and the
SHA-256 of every file this repository reads from it. This script downloads
those release assets, verifies them, and applies `ontology/patches/` on top.
The result lands in the ignored `vendor/open-pulse-ontology/src/ontology/`,
the one directory the runtime, the generator, the tests and the image read.

The checksums are the pin. A release tag can be moved and a release asset can
be re-uploaded, so the version alone would let the ontology change under an
unchanged lock; a file whose bytes differ from the lock is refused instead.

Idempotence matters more than it sounds: a half-applied series is worse than
none, because the generator would emit models for a shape set nobody can
reproduce. So the working files are rewritten from the verified release bytes
first, every time, and the patches are re-applied from scratch. The verified
downloads are kept beside them, so a second run needs no network.

    python scripts/v2/prepare_ontology.py              # fetch if needed, prepare
    python scripts/v2/prepare_ontology.py --check      # verify only, exit 1 if not ready
    python scripts/v2/prepare_ontology.py --pin 3.1.0  # move the lock to another release
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCK_FILE = REPO_ROOT / "config" / "ontology.lock.json"
VENDOR_DIR = REPO_ROOT / "vendor" / "open-pulse-ontology"
PATCH_DIR = REPO_ROOT / "ontology" / "patches"
ONTOLOGY_DIR = VENDOR_DIR / "src" / "ontology"
#: Verified, unpatched release assets, one directory per tag.
RELEASE_CACHE = VENDOR_DIR / "releases"

#: Read by the generator. Kept here so there is one list of the files that
#: matter, rather than a glob that silently picks up new ones.
SHAPE_FILES = {
    "raw": "ontology-shapes-raw.ttl",
    "canonical": "ontology-shapes-canonical.ttl",
    "provenance": "ontology-shapes-provenance.ttl",
}

#: Read as a single merged graph by the generator: enumeration classes are
#: extended across layers (`pulse:PublicationTypeEnumeration` gains eight
#: members in the raw file), so neither file is authoritative alone.
ENUMERATION_FILES = (
    "ontology-enumerations-canonical.ttl",
    "ontology-enumerations-raw.ttl",
)

DEFINITION_FILES = (
    "ontology-definitions-canonical.ttl",
    "ontology-definitions-raw.ttl",
    "ontology-definitions-provenance.ttl",
    "ontology-enumerations-canonical.ttl",
    "ontology-enumerations-raw.ttl",
)

#: Every release asset this repository reads; the lock must cover exactly these.
RELEASE_FILES = tuple(sorted({*SHAPE_FILES.values(), *DEFINITION_FILES}))

_DOWNLOAD_TIMEOUT_SECONDS = 60


def _fail(message: str) -> None:
    print(f"error: {message}", file=sys.stderr)
    raise SystemExit(1)


def read_lock(path: Path | None = None) -> dict:
    """The pinned release: repository, version, tag and per-file SHA-256."""
    path = path or LOCK_FILE
    if not path.is_file():
        _fail(f"{path} is missing; it names the ontology release to fetch")
    lock = json.loads(path.read_text(encoding="utf-8"))
    for key in ("repository", "version", "tag", "files"):
        if not lock.get(key):
            _fail(f"{path.name} has no '{key}'")
    if sorted(lock["files"]) != list(RELEASE_FILES):
        _fail(
            f"{path.name} must list exactly the files this repository reads: "
            + ", ".join(RELEASE_FILES),
        )
    return lock


def asset_url(lock: dict, name: str) -> str:
    return f"{lock['repository'].rstrip('/')}/releases/download/{lock['tag']}/{name}"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _download(url: str) -> bytes:
    if not url.startswith("https://"):
        _fail(f"refusing to fetch a non-https ontology asset: {url}")
    request = urllib.request.Request(  # noqa: S310
        url,
        headers={"User-Agent": "git-metadata-extractor-ontology-prepare"},
    )
    try:
        with urllib.request.urlopen(  # noqa: S310
            request,
            timeout=_DOWNLOAD_TIMEOUT_SECONDS,
        ) as response:
            return response.read()
    except (urllib.error.URLError, TimeoutError) as error:
        _fail(
            f"could not download {url}: {error}. The ontology release assets "
            "are needed once per version; afterwards the copy under "
            f"{RELEASE_CACHE.relative_to(REPO_ROOT).as_posix()}/ is reused.",
        )
    raise AssertionError  # unreachable: _fail raises


def cached_release(lock: dict, *, fetch: bool, download=None) -> Path | None:
    """The directory of verified release assets, downloading what is missing.

    With `fetch=False` nothing is downloaded and `None` means "not all there".
    A cached file whose bytes no longer match the lock is fetched again, so a
    lock moved to another version cannot be served the old version's files.
    """
    cache = RELEASE_CACHE / lock["tag"]
    for name, expected in sorted(lock["files"].items()):
        target = cache / name
        if target.is_file() and _sha256(target.read_bytes()) == expected:
            continue
        if not fetch:
            return None
        data = (download or _download)(asset_url(lock, name))
        actual = _sha256(data)
        if actual != expected:
            _fail(
                f"{name} from {lock['tag']} has SHA-256 {actual}, but "
                f"{LOCK_FILE.name} pins {expected}. The release asset changed "
                "after it was pinned; do not use it until that is explained.",
            )
        cache.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        print(f"  fetched {name}")
    return cache


def patches() -> list[Path]:
    return sorted(PATCH_DIR.glob("[0-9][0-9]-*.patch"))


def _git_apply(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """`git apply` with `root` as the patch's top level.

    The vendor directory is an ignored directory *inside* this repository, and
    there `git apply` resolves patch paths against the repository root and
    silently skips the ones outside the current directory — a no-op that exits
    zero. Capping repository discovery below `root` makes git treat it as a
    plain directory, which is also what it is in the image build.
    """
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(root.parent)}
    return subprocess.run(
        ["git", "apply", *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _write_patched(cache: Path, root: Path, lock: dict) -> None:
    """Rewrite `root/src/ontology` as the release files plus every patch."""
    target = root / "src" / "ontology"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    for name in lock["files"]:
        shutil.copyfile(cache / name, target / name)
    for patch in patches():
        applied = _git_apply(root, str(patch))
        if applied.returncode != 0:
            _fail(
                f"{patch.name} does not apply to {lock['tag']}. The pin probably "
                f"moved; rebase or drop the patch.\n{applied.stderr.strip()}",
            )


def _describe(lock: dict) -> str:
    return f"open-pulse-ontology {lock['tag']} + {len(patches())} patch(es)"


def prepare(*, check_only: bool) -> int:
    lock = read_lock()

    if check_only:
        cache = cached_release(lock, fetch=False)
        if cache is None:
            print(
                f"ontology not prepared; {lock['tag']} is not downloaded. "
                "Run: python scripts/v2/prepare_ontology.py",
            )
            return 1
        # "Ready" means the working files are byte-for-byte what preparing
        # would write, so build that beside them and compare.
        with tempfile.TemporaryDirectory(dir=VENDOR_DIR) as scratch:
            _write_patched(cache, Path(scratch), lock)
            expected_dir = Path(scratch) / "src" / "ontology"
            stale = [
                name
                for name in sorted(lock["files"])
                if not (ONTOLOGY_DIR / name).is_file()
                or (ONTOLOGY_DIR / name).read_bytes()
                != (expected_dir / name).read_bytes()
            ]
        if stale:
            print("ontology not prepared; files differ: " + ", ".join(stale))
            return 1
        print(f"ontology ready: {_describe(lock)}")
        return 0

    cache = cached_release(lock, fetch=True)
    if cache is None:  # fetch=True downloads or exits; this guards the type
        _fail(f"{lock['tag']} could not be fetched")
    _write_patched(cache, VENDOR_DIR, lock)
    for patch in patches():
        print(f"  applied {patch.name}")
    if not patches():
        print("  no patches — the release alone describes the ontology")
    print(f"ontology ready: {_describe(lock)}")
    return 0


def pin(version: str) -> int:
    """Point the lock at another release and record that release's checksums."""
    version = version.removeprefix("v")
    current = read_lock()
    lock = {
        "repository": current["repository"],
        "version": version,
        "tag": f"v{version}",
        "files": {},
    }
    for name in RELEASE_FILES:
        lock["files"][name] = _sha256(_download(asset_url(lock, name)))
        print(f"  {lock['files'][name]}  {name}")
    LOCK_FILE.write_text(
        json.dumps(lock, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(
        f"pinned {lock['tag']} in {LOCK_FILE.relative_to(REPO_ROOT).as_posix()}; "
        "now prepare, regenerate the models and review the patches",
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--check",
        action="store_true",
        help="verify the ontology is prepared; download and modify nothing",
    )
    modes.add_argument(
        "--pin",
        metavar="VERSION",
        help="rewrite the lock for another published release (trusts the "
        "assets as they are now; review the diff)",
    )
    args = parser.parse_args()
    if args.pin:
        return pin(args.pin)
    return prepare(check_only=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
