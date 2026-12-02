# ruff: noqa: INP001, S603
"""Prepare a release: check readiness, bump the version, preview the release notes.

Standard library only, tested under `python -m unittest discover -s tests/dev`.

    python scripts/dev/prepare_release.py check [VERSION]     # read-only
    python scripts/dev/prepare_release.py bump VERSION [--date YYYY-MM-DD]
    python scripts/dev/prepare_release.py notes [VERSION]     # the body CI will publish

How a release happens here (`.github/workflows/publish_image_in_GHCR.yaml`): a
push to `main` builds the image, tags it `latest` and with the `pyproject.toml`
version, and creates the GitHub Release and its `v<version>` tag, with that
version's CHANGELOG section as the body. So the version in `pyproject.toml` is
the release: a merge to `main` without a new version republishes the existing
version's image tag. The workflow creates the tag with its own token, which
starts no other workflow, so the versioned docs need
`just docs-deploy-release <version>` afterwards.

`bump` edits only `pyproject.toml`, the project's own entry in `uv.lock`, and
`CHANGELOG.md` (a dated heading for VERSION under `## [Unreleased]`). It never
commits, tags or pushes.
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

try:  # imported as `scripts.dev.prepare_release` by the tests
    from scripts.dev.prepare_commit import changed_files
except ImportError:  # run as `python scripts/dev/prepare_release.py`
    from prepare_commit import changed_files

REPO_ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = REPO_ROOT / "pyproject.toml"
UV_LOCK = REPO_ROOT / "uv.lock"
CHANGELOG = REPO_ROOT / "CHANGELOG.md"
SOURCES_LOCK = REPO_ROOT / "config" / "services" / "sources.lock.json"
SOURCES_CHECKOUT = REPO_ROOT / "dev" / "open-pulse-sources"
PACKAGE = "git-metadata-extractor"
UNRELEASED = "## [Unreleased]"
#: What a release commit holds besides documentation under docs/.
RELEASE_FILES = frozenset({"pyproject.toml", "uv.lock", "CHANGELOG.md"})

VERSION_RE = re.compile(
    r"(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?(?:\.post(\d+))?(?:\.dev(\d+))?",
)
PRE_RANK = {"a": 0, "b": 1, "rc": 2}
DEV_ONLY_RANK = -1
FINAL_RANK = 3


class ReleaseError(Exception):
    """A release step that cannot go ahead, reported without a traceback."""


# --- versions ---------------------------------------------------------------


def version_key(version: str) -> tuple[object, ...]:
    """A sort key for the PEP 440 forms this project uses (X.Y.Z[aN|bN|rcN][.postN][.devN])."""
    match = VERSION_RE.fullmatch(version)
    if not match:
        message = f"{version!r} is not a version like 3.1.0, 3.1.0rc1 or 3.1.0.dev1"
        raise ReleaseError(message)
    major, minor, patch, pre_label, pre_number, post, dev = match.groups()
    if pre_label:
        pre = (PRE_RANK[pre_label], int(pre_number))
    elif dev and not post:
        pre = (DEV_ONLY_RANK, 0)  # 3.1.0.dev1 sorts before 3.1.0a1
    else:
        pre = (FINAL_RANK, 0)
    return (
        int(major),
        int(minor),
        int(patch),
        pre,
        int(post) if post else -1,
        int(dev) if dev else math.inf,
    )


def is_prerelease(version: str) -> bool:
    match = VERSION_RE.fullmatch(version)
    return bool(match and (match[4] or match[7]))


def next_versions(current: str) -> dict[str, str]:
    major, minor, patch = (
        int(part) for part in VERSION_RE.fullmatch(current).groups()[:3]
    )
    if is_prerelease(current):  # the final release of a candidate comes first
        return {"final": f"{major}.{minor}.{patch}"}
    return {
        "patch": f"{major}.{minor}.{patch + 1}",
        "minor": f"{major}.{minor + 1}.0",
        "major": f"{major + 1}.0.0",
    }


# --- files ------------------------------------------------------------------


def read(path: Path) -> str:
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read()


def write(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def newline_of(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


PROJECT_VERSION = re.compile(r'^version =\s*"([^"]+)"', re.MULTILINE)


def project_version(pyproject: str) -> str:
    """The version as CI reads it: every line starting `version =` (grep), so exactly one."""
    found = PROJECT_VERSION.findall(pyproject)
    if len(found) != 1:
        message = (
            f"pyproject.toml has {len(found)} lines starting `version =`; CI needs one"
        )
        raise ReleaseError(message)
    return found[0]


def set_project_version(pyproject: str, version: str) -> str:
    project_version(pyproject)
    return PROJECT_VERSION.sub(f'version = "{version}"', pyproject, count=1)


LOCK_ENTRY = re.compile(
    r'(\[\[package\]\]\r?\nname = "'
    + re.escape(PACKAGE)
    + r'"\r?\nversion = ")([^"]+)(")',
)


def lock_version(lock: str) -> str | None:
    match = LOCK_ENTRY.search(lock)
    return match[2] if match else None


def set_lock_version(lock: str, version: str) -> str:
    if not LOCK_ENTRY.search(lock):
        message = f"uv.lock has no entry for {PACKAGE}"
        raise ReleaseError(message)
    return LOCK_ENTRY.sub(lambda m: m[1] + version + m[3], lock, count=1)


# --- changelog --------------------------------------------------------------


def section(changelog: str, heading: str) -> str | None:
    """The section whose `## [` heading starts with `heading`, up to the next one."""
    lines = changelog.replace("\r\n", "\n").split("\n")
    for start, line in enumerate(lines):
        if line.startswith(heading):
            end = next(
                (
                    i
                    for i in range(start + 1, len(lines))
                    if lines[i].startswith("## [")
                ),
                len(lines),
            )
            return "\n".join(lines[start:end]).strip()
    return None


def entries(section_text: str | None) -> Counter[str]:
    """Bullet entries per `###` subsection (`-` for bullets before any subsection)."""
    counts: Counter[str] = Counter()
    current = "-"
    for line in (section_text or "").split("\n"):
        if line.startswith("### "):
            current = line[4:].strip()
        elif line.startswith("- "):
            counts[current] += 1
    return counts


def rotate(changelog: str, version: str, date: str) -> str:
    """Give the Unreleased entries a dated VERSION heading, leaving Unreleased empty."""
    eol = newline_of(changelog)
    lines = changelog.split(eol)
    try:
        index = lines.index(UNRELEASED)
    except ValueError:
        message = f"CHANGELOG.md has no `{UNRELEASED}` heading"
        raise ReleaseError(message) from None
    heading = f"## [{version}] — {date}"
    return eol.join([*lines[: index + 1], "", heading, *lines[index + 1 :]])


def ci_release_notes(changelog: str, version: str) -> str | None:
    """The GitHub Release body publish_image_in_GHCR.yaml extracts, emulated.

    Its awk passes `[VERSION]` as a regular expression, and the brackets make a
    character class: the first `## [` heading holding any of the version's
    characters wins. A version without a section therefore gets an older
    version's notes instead of the "No changelog entry found" fallback, and a
    pre-release (`r` and `c` occur in "Unreleased") gets the Unreleased section.
    """
    pattern = re.compile("[" + version + "]")
    content: list[str] = []
    found = False
    for line in changelog.replace("\r\n", "\n").split("\n"):
        if line.startswith("## ["):
            if found:
                break
            if pattern.search(line):
                found = True
                content.append(line)
                continue
        if found:
            content.append(line)
    return "\n".join(content).strip() or None


def changelog_findings(
    changelog: str,
    version: str,
    *,
    bumped: bool,
    date: str,
) -> list[tuple[str, str]]:
    """Whether the CHANGELOG can carry VERSION, before or after `bump`."""
    findings: list[tuple[str, str]] = []
    unreleased = entries(section(changelog, UNRELEASED))
    if bumped:
        planned = changelog
        released = entries(section(changelog, f"## [{version}]"))
        if not released:
            findings.append(("BLOCK", f"no entries under `## [{version}]`"))
        if unreleased:
            findings.append(
                (
                    "WARN",
                    f"{sum(unreleased.values())} entries still under Unreleased "
                    "are not part of this release",
                ),
            )
    else:
        released = unreleased
        if section(changelog, f"## [{version}]") is not None:
            findings.append(
                ("BLOCK", f"CHANGELOG.md already has a `## [{version}]` section"),
            )
        if not unreleased:
            findings.append(("BLOCK", "nothing under `## [Unreleased]` to release"))
        planned = rotate(changelog, version, date)
    intended = section(planned, f"## [{version}]")
    published = ci_release_notes(planned, version)
    if intended and published != intended:
        first = (published or "the fallback text").split("\n", 1)[0]
        findings.append(
            (
                "BLOCK",
                f"CI would publish a different section as the release notes ({first!r}); "
                "see ci_release_notes in scripts/dev/prepare_release.py",
            ),
        )
    if not findings:
        counts = ", ".join(f"{n} {name}" for name, n in released.items())
        findings.append(("PASS", f"CHANGELOG carries {version}: {counts}"))
    return findings


# --- sources pairing --------------------------------------------------------


def sources_findings(version: str, sources_version: str) -> list[tuple[str, str]]:
    """docs/cross-repo-contract.md: a stable release pairs with a stable sources version."""
    if is_prerelease(sources_version) and not is_prerelease(version):
        return [
            (
                "BLOCK",
                f"sources lock is at {sources_version}: a stable release pairs with a "
                "stable sources version (cross-repo-contract.md, release order step 2)",
            ),
        ]
    return [("PASS", f"sources lock at {sources_version}")]


def run(argv: list[str], cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def sources_checks() -> list[tuple[str, str]]:
    lock = json.loads(read(SOURCES_LOCK))
    checked = run([sys.executable, "scripts/dev/sources_checkout.py", "--check"])
    last = (checked.stdout + checked.stderr).strip().splitlines()[-1:] or ["no output"]
    findings = [
        ("PASS" if checked.returncode == 0 else "BLOCK", f"sources-check: {last[0]}"),
    ]
    if not SOURCES_CHECKOUT.is_dir():
        return [*findings, ("WARN", "no sources checkout: run just sources-setup")]
    branches = run(
        ["git", "branch", "-r", "--contains", lock["revision"]],
        cwd=SOURCES_CHECKOUT,
    ).stdout.split()
    if branches:
        findings.append(
            ("PASS", f"locked sources commit is on {branches[0]} (as last fetched)"),
        )
    else:
        findings.append(
            (
                "WARN",
                "locked sources commit is on no remote branch as last fetched: publish it "
                "before CI must fetch it (cross-repo-contract.md, step 1)",
            ),
        )
    return findings


# --- repository state -------------------------------------------------------


def git(*args: str) -> str:
    proc = run(["git", *args])
    if proc.returncode:
        message = f"git {' '.join(args)} failed: {proc.stderr.strip()}"
        raise ReleaseError(message)
    return proc.stdout.strip()


def release_tags() -> list[str]:
    """`v`-prefixed version tags, oldest first."""
    tags = [
        tag[1:]
        for tag in git("tag", "--list", "v*").split()
        if VERSION_RE.fullmatch(tag[1:])
    ]
    return sorted(tags, key=version_key)


def today() -> str:
    return datetime.datetime.now(datetime.timezone.utc).astimezone().date().isoformat()


def state_findings(version: str, current: str) -> list[tuple[str, str]]:
    findings: list[tuple[str, str]] = []
    tags = release_tags()
    if f"v{version}" in {f"v{tag}" for tag in tags}:
        findings.append(("BLOCK", f"tag v{version} already exists"))
    if tags and version_key(version) <= version_key(tags[-1]):
        findings.append(
            ("BLOCK", f"{version} is not after the latest release tag v{tags[-1]}"),
        )
    if version != current and version_key(version) <= version_key(current):
        findings.append(
            ("BLOCK", f"{version} is not after the current version {current}"),
        )
    stray = [
        c.path
        for c in changed_files()
        if c.path not in RELEASE_FILES and not c.path.startswith("docs/")
    ]
    if stray:
        findings.append(
            (
                "WARN",
                f"{len(stray)} uncommitted paths outside the release files "
                f"(e.g. {', '.join(stray[:3])}); commit or leave them out of the release commit",
            ),
        )
    return findings


# --- commands ---------------------------------------------------------------


def print_status() -> str:
    current = project_version(read(PYPROJECT))
    tags = release_tags()
    latest = tags[-1] if tags else None
    since = git("rev-list", "--count", f"v{latest}..HEAD") if latest else "?"
    counts = entries(section(read(CHANGELOG), UNRELEASED))
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    print(f"Current version   {current} (pyproject.toml)")
    print(
        f"Latest release    v{latest}, {since} commits since"
        if latest
        else "No release tags",
    )
    print(
        f"Branch            {branch}; a release is published when its version reaches main",
    )
    summary = ", ".join(f"{n} {name}" for name, n in counts.items()) or "empty"
    print(f"Unreleased        {summary}")
    options = ", ".join(
        f"{kind} {value}" for kind, value in next_versions(current).items()
    )
    print(f"Next              {options}")
    return current


def cmd_check(args: argparse.Namespace) -> int:
    current = print_status()
    if not args.version:
        return 0
    version = args.version
    version_key(version)
    findings: list[tuple[str, str]] = []
    if lock_version(read(UV_LOCK)) != current:
        findings.append(("BLOCK", "uv.lock's own version differs from pyproject.toml"))
    findings += state_findings(version, current)
    findings += changelog_findings(
        read(CHANGELOG),
        version,
        bumped=version == current,
        date=today(),
    )
    findings += sources_findings(version, json.loads(read(SOURCES_LOCK))["version"])
    findings += sources_checks()
    print(
        f"\nRelease {version} ({'bumped' if version == current else 'not bumped yet'})",
    )
    for severity, message in findings:
        print(f"  {severity:<5} {message}")
    blocked = any(severity == "BLOCK" for severity, _ in findings)
    print(f"\nResult: {'BLOCKED' if blocked else 'READY'}")
    return 1 if blocked else 0


def cmd_bump(args: argparse.Namespace) -> int:
    pyproject, lock, changelog = read(PYPROJECT), read(UV_LOCK), read(CHANGELOG)
    current = project_version(pyproject)
    version = args.version
    if version == current:
        message = f"pyproject.toml is already at {version}"
        raise ReleaseError(message)
    blocking = [
        message
        for severity, message in (
            *state_findings(version, current),
            *changelog_findings(changelog, version, bumped=False, date=args.date),
        )
        if severity == "BLOCK"
    ]
    if blocking:
        raise ReleaseError("; ".join(blocking))
    write(PYPROJECT, set_project_version(pyproject, version))
    write(UV_LOCK, set_lock_version(lock, version))
    write(CHANGELOG, rotate(changelog, version, args.date))
    print(f"Bumped {current} -> {version}: pyproject.toml, uv.lock, CHANGELOG.md")
    print("Release notes CI will publish:\n")
    print(ci_release_notes(read(CHANGELOG), version))
    return 0


def cmd_notes(args: argparse.Namespace) -> int:
    changelog = read(CHANGELOG)
    version = args.version or project_version(read(PYPROJECT))
    published = ci_release_notes(changelog, version)
    print(published or f"(none: CI would publish the fallback for v{version})")
    if published != section(changelog, f"## [{version}]"):
        print(f"\nWARNING: this is not the `## [{version}]` section.", file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="status, and readiness for VERSION")
    check.add_argument("version", nargs="?")
    bump = commands.add_parser(
        "bump",
        help="set VERSION and date its CHANGELOG section",
    )
    bump.add_argument("version")
    bump.add_argument("--date", default=today(), help="release date (default: today)")
    notes = commands.add_parser("notes", help="the GitHub Release body CI will extract")
    notes.add_argument("version", nargs="?")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    handler = {"check": cmd_check, "bump": cmd_bump, "notes": cmd_notes}[args.command]
    try:
        return handler(args)
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
