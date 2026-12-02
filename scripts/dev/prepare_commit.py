# ruff: noqa: INP001, S603
"""Prepare a commit: select the changed files, run the checks they call for, scan the diff.

Standard library only, like the rest of `scripts/dev`, and tested under
`python -m unittest discover -s tests/dev`. Checks run with the interpreter
running this script, so use the project virtualenv (`.venv/bin/python`, or
`.venv-win/Scripts/python.exe` on a Windows host).

    python scripts/dev/prepare_commit.py plan [PATH ...] [--staged] [--full]
    python scripts/dev/prepare_commit.py run  [PATH ...] [--staged] [--full] [--all-hooks]
    python scripts/dev/prepare_commit.py message FILE      # or - for stdin

Selection: every staged, unstaged and untracked change, narrowed to PATHs
(files or directories) when given, or to the index with `--staged`. Pass the
paths you mean to commit when other work shares the working tree. Changed lines
are always read from the working tree against HEAD, which is what checks see.

`run`, in order:

1. pre-commit's hooks on the selected files (`--files`, so nothing is stashed).
   The whitespace and end-of-file fixers may edit files in place; those are
   listed. The two ruff hooks are skipped unless `--all-hooks`: they fix and
   format whole files, and most existing modules predate `ruff format` and the
   current rules, so one changed line in such a module would arrive with an
   unrelated diff (about 100 lines measured on `pipeline/run.py`).
2. ruff at the version the project pins, judged against HEAD. Only violations
   the change introduced fail: on a changed line, or of a rule whose count in
   the file rose. Formatting is enforced on new files and on files that were
   formatted at HEAD, and checked hunk by hunk elsewhere.
3. The gates the paths call for: generated models, the prepared ontology,
   mapping config, the v2 suite as CI runs it, `tests/dev`, `tests/docs` and
   the docs build. `--full` runs all of them, whatever changed.
4. A scan of added lines and files: known token formats, values of
   secret-named variables from `.env` or the environment (reported by name,
   never by value), paths that are never committed, nested repositories and
   large files.

Nothing is staged or committed. `message` checks a draft commit message
against the no-attribution rule and asks git whether it would read the last
paragraph as trailers.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

try:  # imported as `scripts.dev.prepare_commit` by the tests
    from scripts.dev.instance import parse_env_file
except ImportError:  # run as `python scripts/dev/prepare_commit.py`
    from instance import parse_env_file

REPO_ROOT = Path(__file__).resolve().parents[2]
LOG_DIR = REPO_ROOT / ".cache" / "prepare-commit"
PY = sys.executable
MARKERS = "not live_provider and not llm_integration"
#: Blank model credentials for test runs, as `just test` does.
NO_LLM = (("OPENAI_API_KEY", ""), ("OPENROUTER_API_KEY", ""), ("RCP_TOKEN", ""))
RUFF_HOOKS = ("ruff-check", "ruff-format")
LARGE_FILE_BYTES = 1 << 20
SUBJECT_LIMIT = 72
MIN_SECRET_LENGTH = 12
DETAIL_LINES = 25
FAILURES_SHOWN = 10


class UsageError(Exception):
    """A request this helper cannot act on, reported without a traceback."""


@dataclass(frozen=True)
class Change:
    """One `git status` entry: `index` and `worktree` are its two status columns."""

    path: str
    index: str
    worktree: str
    origin: str | None = None  # where a staged rename or copy came from

    @property
    def new(self) -> bool:
        return self.index in {"?", "A"}

    @property
    def deleted(self) -> bool:
        return "D" in {self.index, self.worktree}

    @property
    def code(self) -> str:
        return self.index + self.worktree


@dataclass(frozen=True)
class Check:
    name: str
    argv: tuple[str, ...]
    why: str
    env: tuple[tuple[str, str], ...] = ()
    requires: str | None = None
    # Tools whose exact pyproject.toml pin the gate's output depends on.
    pinned: tuple[str, ...] = ()


@dataclass
class Result:
    name: str
    status: str  # PASS, WARN, FAIL or SKIP
    summary: str
    seconds: float = 0.0
    details: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Violation:
    path: str
    row: int
    code: str
    message: str


Delta = tuple[list[tuple[int, int]], dict[int, str]]  # added ranges, added lines


def importable(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def run_process(
    argv: list[str],
    *,
    stdin: str | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=REPO_ROOT,
        input=stdin,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def git(*args: str, stdin: str | None = None) -> str:
    proc = run_process(["git", *args], stdin=stdin)
    if proc.returncode:
        message = f"git {' '.join(args)} failed: {proc.stderr.strip()}"
        raise UsageError(message)
    return proc.stdout


# --- selection --------------------------------------------------------------


def parse_status(output: str) -> list[Change]:
    """Parse `git status --porcelain=v1 -z`; a rename's origin is its own field."""
    changes: list[Change] = []
    fields = iter(output.split("\0"))
    for entry in fields:
        if len(entry) < 4:  # noqa: PLR2004 - "XY " plus at least one character
            continue
        index, worktree, path = entry[0], entry[1], entry[3:]
        origin = next(fields, None) if index in {"R", "C"} else None
        changes.append(Change(path, index, worktree, origin))
    return changes


def changed_files() -> list[Change]:
    """Every change git would let you commit.

    A submodule with edits inside it (the prepared ontology carries its patches
    that way) is not one: only a moved submodule commit is.
    """
    return parse_status(
        git(
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--ignore-submodules=dirty",
        ),
    )


def repo_relative(path: str) -> str:
    resolved = (Path.cwd() / path).resolve()
    try:
        relative = resolved.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        message = f"{path} is outside the repository"
        raise UsageError(message) from None
    return "" if relative == "." else relative


def select(
    changes: list[Change],
    paths: list[str] | tuple[str, ...] = (),
    *,
    staged: bool = False,
) -> list[Change]:
    prefixes = [repo_relative(path) for path in paths]

    def wanted(path: str) -> bool:
        return not prefixes or any(
            not prefix or path == prefix or path.startswith(prefix.rstrip("/") + "/")
            for prefix in prefixes
        )

    return [
        change
        for change in changes
        if wanted(change.path) and not (staged and change.index in {" ", "?"})
    ]


# --- what the change added --------------------------------------------------

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def parse_diff(text: str) -> Delta:
    """Added-line ranges (inclusive) and added lines by number, from `git diff -U0`."""
    ranges: list[tuple[int, int]] = []
    lines: dict[int, str] = {}
    row = 0
    for line in text.split("\n"):
        header = HUNK.match(line)
        if header:
            row, count = int(header[1]), int(header[2] or 1)
            if count:
                ranges.append((row, row + count - 1))
        elif row and line.startswith("+"):
            lines[row] = line[1:].rstrip("\r")
            row += 1
    return ranges, lines


def file_delta(change: Change) -> Delta:
    """What the change added to one file: every line, for a new file."""
    if change.new:
        try:
            text = (REPO_ROOT / change.path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):  # binary, or a directory
            return [], {}
        lines = dict(enumerate(text.splitlines(), start=1))
        return ([(1, len(lines))] if lines else []), lines
    paths = [change.origin, change.path] if change.origin else [change.path]
    return parse_diff(
        git("diff", "-U0", "--no-color", "--no-ext-diff", "-M", "HEAD", "--", *paths),
    )


def head_source(change: Change) -> str | None:
    if change.new:
        return None
    try:
        return git("show", f"HEAD:{change.origin or change.path}")
    except UsageError:
        return None


# --- gates ------------------------------------------------------------------

_XDIST = ("-n", "4", "--dist=loadfile") if importable("xdist") else ()

MODELS = Check(
    "v2-models-check",
    (PY, "scripts/v2/generate_v2_models.py", "--check"),
    "JSON Schemas regenerate to the committed Pydantic models",
    env=(("PYTHONPATH", "."),),
    # Compared byte for byte: another codegen or ruff version reports drift that
    # is not there, and regenerating with it would commit that drift.
    pinned=("datamodel-code-generator", "ruff"),
)
PREPARE_ONTOLOGY = Check(
    "ontology-prepare-check",
    (PY, "scripts/v2/prepare_ontology.py", "--check"),
    "the pinned ontology has every patch applied",
)
ONTOLOGY_MODELS = Check(
    "ontology-models-check",
    (PY, "scripts/v2/generate_from_ontology.py", "--check"),
    "schema/generated matches the patched TTL",
)
MAPPING = Check(
    "mapping-check",
    (PY, "-m", "git_metadata_extractor.mapping", "--check"),
    "mapping YAML validates against its typed config",
)
V2_SUITE = Check(
    "tests-v2",
    (PY, "-m", "pytest", "tests/v2/", *_XDIST, "-m", MARKERS, "-q", "-p", "no:testmon"),
    "the scoped v2 suite, as CI runs it",
    env=NO_LLM,
    requires="pytest",
)
DEV_TESTS = Check(
    "tests-dev",
    (PY, "-m", "unittest", "discover", "-s", "tests/dev"),
    "dev tooling tests (stdlib)",
)
SOURCES = Check(
    "sources-check",
    (PY, "scripts/dev/sources_checkout.py", "--check"),
    "the sources checkout matches config/services/sources.lock.json",
)
DOCS_TESTS = Check(
    "tests-docs",
    (PY, "-m", "unittest", "discover", "-s", "tests/docs"),
    "Pages assembler tests",
)
DOCS_BUILD = Check(
    "docs-build",
    (PY, "scripts/docs/build_site.py"),
    "strict docs build into the ignored site/, as CI runs it",
    requires="mkdocs",
)

ONTOLOGY_PATHS = (
    "vendor/open-pulse-ontology",
    "ontology/",
    "scripts/v2/prepare_ontology.py",
    "scripts/v2/generate_from_ontology.py",
    "scripts/v2/ontology_reader.py",
    "git_metadata_extractor/schema/generated/",
)
V2_PATHS = (
    "git_metadata_extractor/",
    "tests/v2/",
    "scripts/v2/",
    "scripts/explain/",
    "ontology/",
    "vendor/",
    "config/",
    "pyproject.toml",
)
DOCS_PATHS = ("docs/", "scripts/docs/", "tests/docs/", "mkdocs.yml")

#: (path prefixes, gate): a gate runs when any selected path starts with a prefix.
GATES: tuple[tuple[tuple[str, ...], Check], ...] = (
    (
        (
            "git_metadata_extractor/schema/json/",
            "git_metadata_extractor/schema/models/",
            "scripts/v2/generate_v2_models.py",
            "pyproject.toml",
        ),
        MODELS,
    ),
    (ONTOLOGY_PATHS, PREPARE_ONTOLOGY),
    (ONTOLOGY_PATHS, ONTOLOGY_MODELS),
    (("git_metadata_extractor/mapping/",), MAPPING),
    (V2_PATHS, V2_SUITE),
    (("scripts/dev/", "tests/dev/", "config/services/sources.lock.json"), DEV_TESTS),
    (("config/services/sources.lock.json", "scripts/dev/sources_checkout.py"), SOURCES),
    (DOCS_PATHS, DOCS_TESTS),
    (DOCS_PATHS, DOCS_BUILD),
)

#: Paths whose checks this helper cannot run, and what to do instead.
ADVISORIES: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("tests/contracts/",),
        "tests/contracts need the sources checkout installed (pip install -e "
        "dev/open-pulse-sources); CI runs them in sources-contract.yml",
    ),
    (
        ("tools/", ".github/", ".devcontainer/"),
        "image, deploy or CI configuration changed: build or run it yourself "
        "(e.g. docker build -f tools/image/Dockerfile .); this helper does not",
    ),
    (
        (".pre-commit-config.yaml",),
        "hook configuration changed: run with --all-hooks to exercise every hook",
    ),
)


def _touches(paths: list[str], prefixes: tuple[str, ...]) -> bool:
    return any(path.startswith(prefix) for path in paths for prefix in prefixes)


def plan_gates(paths: list[str], *, full: bool) -> list[Check]:
    gates: dict[str, Check] = {}
    for prefixes, gate in GATES:
        if full or _touches(paths, prefixes):
            gates.setdefault(gate.name, gate)
    return list(gates.values())


def advisories(paths: list[str]) -> list[str]:
    return [text for prefixes, text in ADVISORIES if _touches(paths, prefixes)]


def write_log(name: str, output: str) -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = LOG_DIR / f"{name}.log"
    path.write_text(output, encoding="utf-8")
    return path


PIN = re.compile(r'"([A-Za-z0-9_.-]+)==([^"]+)"')


def pin_mismatches(
    distributions: tuple[str, ...],
    pyproject: str | None = None,
) -> list[str]:
    """Pinned tools whose installed version is not the `==` pin in pyproject.toml."""
    if pyproject is None:
        pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    pins = dict(PIN.findall(pyproject))
    found = []
    for name in distributions:
        try:
            installed = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            installed = "not installed"
        if name in pins and installed != pins[name]:
            found.append(f"{name} {installed} (pinned {pins[name]})")
    return found


def gate_env(gate: Check) -> dict[str, str]:
    """The environment of an activated virtualenv, plus the gate's own variables.

    Gates shell out to console scripts (`datamodel-codegen`, `ruff`) by name, so
    the interpreter's scripts directory goes first on PATH: an unactivated venv
    would otherwise resolve them elsewhere, or not at all.
    """
    path = os.pathsep.join(filter(None, (str(Path(PY).parent), os.environ.get("PATH"))))
    return {**os.environ, "PATH": path, **dict(gate.env)}


def run_gate(gate: Check) -> Result:
    if gate.requires and not importable(gate.requires):
        return Result(gate.name, "SKIP", f"{gate.requires} is not installed here")
    mismatched = pin_mismatches(gate.pinned)
    if mismatched:
        summary = "toolchain differs from the dev-extra pins; install them to run this"
        return Result(gate.name, "SKIP", summary, details=mismatched)
    start = time.monotonic()
    proc = run_process(list(gate.argv), env=gate_env(gate))
    seconds = time.monotonic() - start
    output = proc.stdout + proc.stderr
    log = write_log(gate.name, output)
    lines = [line.rstrip() for line in output.splitlines() if line.strip()]
    if proc.returncode == 0:
        return Result(
            gate.name,
            "PASS",
            lines[-1].strip("= ") if lines else "ok",
            seconds,
        )
    return Result(
        gate.name,
        "FAIL",
        f"exit {proc.returncode}; full log {log.relative_to(REPO_ROOT).as_posix()}",
        seconds,
        failure_details(lines),
    )


def failure_details(lines: list[str]) -> list[str]:
    """A test run's failing ids, capped, then its summary; otherwise the output's tail."""
    failures = [line for line in lines if line.startswith(("FAILED", "ERROR"))]
    if not failures:
        return lines[-DETAIL_LINES:]
    shown = failures[:FAILURES_SHOWN]
    if len(failures) > FAILURES_SHOWN:
        shown.append(f"... and {len(failures) - FAILURES_SHOWN} more")
    return [*shown, lines[-1].strip("= ")]


# --- pre-commit -------------------------------------------------------------

#: Hooks that edit files. pre-commit announces an edit only when `git diff`
#: shows it, which misses untracked files; these hooks' own `Fixing <file>`
#: lines cover that case.
FIXER_HOOKS = frozenset(
    {"end-of-file-fixer", "trailing-whitespace", "mixed-line-ending"},
)


def hook_outcomes(output: str) -> tuple[list[str], list[str]]:
    """Failed pre-commit hooks, split into (only fixed files, really failed)."""
    fixed: list[str] = []
    failed: list[str] = []
    for block in re.split(r"^- hook id: ", output, flags=re.MULTILINE)[1:]:
        hook = block.split("\n", 1)[0].strip()
        edited = "- files were modified by this hook" in block or (
            hook in FIXER_HOOKS and "\nFixing " in block
        )
        (fixed if edited else failed).append(hook)
    return fixed, failed


def hook_failure_lines(output: str) -> list[str]:
    """pre-commit's report without the hooks that passed or had nothing to check."""
    return [
        line
        for line in output.strip().splitlines()
        if line.strip() and not line.rstrip().endswith(("Passed", "Skipped"))
    ][-DETAIL_LINES:]


def digest(path: str) -> str:
    return hashlib.sha256((REPO_ROOT / path).read_bytes()).hexdigest()


def run_pre_commit(changes: list[Change], *, all_hooks: bool) -> Result:
    files = [
        c.path for c in changes if not c.deleted and (REPO_ROOT / c.path).is_file()
    ]
    if not files:
        return Result("pre-commit", "SKIP", "no files to check")
    if not importable("pre_commit"):
        return Result(
            "pre-commit",
            "SKIP",
            "pre-commit is not installed here (dev extra)",
        )
    env = dict(os.environ)
    if not all_hooks:
        env["SKIP"] = ",".join(filter(None, (env.get("SKIP", ""), *RUFF_HOOKS)))
    before = {path: digest(path) for path in files}
    start = time.monotonic()
    proc = run_process(
        [PY, "-m", "pre_commit", "run", "--color", "never", "--files", *files],
        env=env,
    )
    seconds = time.monotonic() - start
    log = write_log("pre-commit", proc.stdout + proc.stderr)
    modified = [path for path in files if digest(path) != before[path]]
    fixed, failed = hook_outcomes(proc.stdout)
    skipped = "" if all_hooks else ", ruff hooks skipped"
    scope = f"{len(files)} files{skipped}"
    if proc.returncode == 0:
        return Result("pre-commit", "PASS", scope, seconds)
    if failed or not modified:
        return Result(
            "pre-commit",
            "FAIL",
            f"{', '.join(failed) or 'pre-commit'} failed on {scope}; "
            f"full log {log.relative_to(REPO_ROOT).as_posix()}",
            seconds,
            hook_failure_lines(proc.stdout + proc.stderr),
        )
    return Result(
        "pre-commit",
        "WARN",
        f"{scope}; {', '.join(fixed)} fixed {len(modified)} files in place, re-read their diff",
        seconds,
        modified,
    )


# --- ruff -------------------------------------------------------------------


def ruff(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return run_process([PY, "-m", "ruff", *args], stdin=stdin)


def parse_violations(output: str) -> list[Violation]:
    found = []
    for item in json.loads(output or "[]"):
        filename = Path(item["filename"])
        try:
            path = filename.resolve().relative_to(REPO_ROOT).as_posix()
        except ValueError:
            path = filename.as_posix()
        found.append(
            Violation(
                path,
                item["location"]["row"],
                item.get("code") or "syntax-error",
                item["message"],
            ),
        )
    return found


def introduced(
    current: list[Violation],
    head_counts: Counter[str] | None,
    added: set[int],
) -> list[Violation]:
    """Violations the change introduced: on an added line, or of a rule whose count rose.

    `head_counts` is None for a new file, where every violation is the change's own.
    """
    if head_counts is None:
        return list(current)
    counts = Counter(v.code for v in current)
    rose = {code for code, count in counts.items() if count > head_counts.get(code, 0)}
    return [v for v in current if v.row in added or v.code in rose]


def _lint_json(
    *args: str,
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return ruff(
        "check",
        "--no-fix",
        "--exit-zero",
        "--output-format",
        "json",
        *args,
        stdin=stdin,
    )


def lint(files: list[Change], deltas: dict[str, Delta]) -> Result:
    start = time.monotonic()
    proc = _lint_json(*(c.path for c in files))
    if proc.returncode:
        return Result(
            "ruff-check",
            "FAIL",
            "ruff could not run",
            0.0,
            proc.stderr.splitlines()[-5:],
        )
    by_path: dict[str, list[Violation]] = defaultdict(list)
    for violation in parse_violations(proc.stdout):
        by_path[violation.path].append(violation)
    new: list[Violation] = []
    for change in files:
        source = head_source(change)
        head = None
        if source is not None:
            head_proc = _lint_json("--stdin-filename", change.path, "-", stdin=source)
            head = Counter(v.code for v in parse_violations(head_proc.stdout))
        new += introduced(
            by_path.get(change.path, []),
            head,
            set(deltas[change.path][1]),
        )
    seconds = time.monotonic() - start
    total = sum(len(found) for found in by_path.values())
    summary = f"{len(new)} introduced, {total - len(new)} already in these files"
    details = [f"{v.path}:{v.row} {v.code} {v.message}" for v in new[:DETAIL_LINES]]
    return Result("ruff-check", "FAIL" if new else "PASS", summary, seconds, details)


def needs_format(path: str, *options: str, stdin: str | None = None) -> bool:
    """Whether `ruff format` would change the file (or `stdin`, named as `path`)."""
    target = ("--stdin-filename", path, "-") if stdin is not None else (path,)
    return ruff("format", "--check", *options, *target, stdin=stdin).returncode != 0


def check_format(files: list[Change], deltas: dict[str, Delta]) -> Result:
    """Whole-file formatting where that adds no churn; changed hunks elsewhere.

    Hunks are listed bottom-up, so formatting them in order keeps the line
    numbers of the ones still to do.
    """
    start = time.monotonic()
    whole: list[str] = []
    hunks: list[str] = []
    for change in files:
        source = head_source(change)
        if source is None or not needs_format(change.path, stdin=source):
            if needs_format(change.path):
                whole.append(change.path)
            continue
        hunks += [
            f"{change.path} --range {first}-{last}"
            for first, last in reversed(deltas[change.path][0])
            if needs_format(change.path, "--range", f"{first}-{last}")
        ]
    seconds = time.monotonic() - start
    if not whole and not hunks:
        return Result("ruff-format", "PASS", f"{len(files)} files", seconds)
    parts = [f"{len(whole)} new or already-formatted files"] if whole else []
    if hunks:
        parts.append(f"{len(hunks)} changed hunks in unformatted files")
    return Result(
        "ruff-format",
        "FAIL" if whole else "WARN",
        f"{' and '.join(parts)} differ from ruff format; run the commands in order",
        seconds,
        [f"ruff format {target}" for target in (*whole, *hunks)],
    )


def check_ruff(changes: list[Change], deltas: dict[str, Delta]) -> list[Result]:
    files = [c for c in changes if c.path.endswith((".py", ".pyi")) and not c.deleted]
    if not files:
        return []
    if not importable("ruff"):
        return [Result("ruff", "SKIP", "ruff is not installed here (dev extra)")]
    return [lint(files, deltas), check_format(files, deltas)]


# --- scan -------------------------------------------------------------------

NEVER_COMMIT = (
    (
        re.compile(r"(?:^|/)\.env(?!\.example$|\.template$|\.sample$)[^/]*$"),
        "secret-bearing env file",
    ),
    (re.compile(r"^dev/"), "local-only development area"),
    (re.compile(r"^data/"), "generated data, which can hold personal data"),
    (re.compile(r"^(?:\.cache|logs)/"), "local cache or log"),
    (re.compile(r"^\.claude/settings\.local\.json$"), "personal Claude Code settings"),
    (re.compile(r"\.(?:db|sqlite3?)$"), "database file"),
)
TOKEN_PATTERNS = (
    ("GitHub token", re.compile(r"\b(?:gh[opsur]_[A-Za-z0-9]{36}|github_pat_\w{40,})")),
    ("OpenAI/OpenRouter key", re.compile(r"\bsk-(?:or-v1-|proj-)?[A-Za-z0-9_-]{32,}")),
    ("Hugging Face token", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("private key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
)
SECRET_NAME = re.compile(
    r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_?KEY",
    re.IGNORECASE,
)


def secret_values(*sources: dict[str, str]) -> dict[str, str]:
    """Values of secret-named variables, mapped to the variable's name.

    Used only to recognise a leaked value; callers report the name, never the value.
    Comma-separated pools (`GME_GITHUB_TOKEN=t1,t2`) count as separate values.
    """
    found: dict[str, str] = {}
    for source in sources:
        for name, value in source.items():
            if SECRET_NAME.search(name):
                for part in value.split(","):
                    candidate = part.strip()
                    if len(candidate) >= MIN_SECRET_LENGTH:
                        found.setdefault(candidate, name)
    return found


def scan(
    changes: list[Change],
    deltas: dict[str, Delta],
    secrets: dict[str, str],
) -> list[tuple[str, str]]:
    findings: list[tuple[str, str]] = []
    for change in changes:
        path = REPO_ROOT / change.path
        if not change.deleted:
            findings += [
                ("BLOCK", f"{change.path}: {reason}; never commit it")
                for pattern, reason in NEVER_COMMIT
                if pattern.search(change.path)
            ]
        if change.new and (change.path.endswith("/") or (path / ".git").exists()):
            findings.append(
                ("BLOCK", f"{change.path}: nested Git repository; never stage it"),
            )
        if change.new and path.is_file() and path.stat().st_size > LARGE_FILE_BYTES:
            size = path.stat().st_size / LARGE_FILE_BYTES
            findings.append(("WARN", f"{change.path}: new {size:.1f} MiB file"))
        for row, text in deltas.get(change.path, ([], {}))[1].items():
            findings += [
                ("BLOCK", f"{change.path}:{row}: looks like a {label}")
                for label, pattern in TOKEN_PATTERNS
                if pattern.search(text)
            ]
            findings += [
                ("BLOCK", f"{change.path}:{row}: contains the value of {name}")
                for value, name in secrets.items()
                if value in text
            ]
    return findings


# --- commit message ---------------------------------------------------------

ATTRIBUTION = re.compile(
    r"co-authored-by|generated (?:with|by)\b.*\bclaude|noreply@anthropic\.com|\U0001f916",
    re.IGNORECASE,
)


def check_message(text: str) -> list[str]:
    lines = [line.rstrip() for line in text.strip().split("\n")]
    if not lines[0]:
        return ["the message is empty"]
    problems = []
    if len(lines[0]) > SUBJECT_LIMIT:
        problems.append(
            f"subject is {len(lines[0])} characters; keep it within {SUBJECT_LIMIT}",
        )
    if len(lines) > 1 and lines[1]:
        problems.append("leave a blank line after the subject")
    message = "\n".join(lines) + "\n"
    if ATTRIBUTION.search(message):
        problems.append("tool or co-author attribution: commits here carry none")
    trailers = git("interpret-trailers", "--parse", stdin=message).splitlines()
    if trailers:
        keys = ", ".join(sorted({line.split(":", 1)[0] for line in trailers}))
        problems.append(
            f"git reads the last paragraph as trailers ({keys}); "
            "reword it so its lines are not `Key: value`",
        )
    return problems


# --- commands ---------------------------------------------------------------


def print_selection(selected: list[Change], others: list[Change]) -> None:
    print(
        f"Selected {len(selected)} changed paths (columns: index, worktree; ?? = untracked)",
    )
    for change in selected:
        origin = f"  (from {change.origin})" if change.origin else ""
        print(f"  {change.code}  {change.path}{origin}")
    if others:
        print(
            f"Not selected: {len(others)} paths (other work; left out of this commit)",
        )
        for change in others:
            print(f"  {change.code}  {change.path}")


def _selection(args: argparse.Namespace) -> tuple[list[Change], list[Change]]:
    changes = changed_files()
    selected = select(changes, args.paths, staged=args.staged)
    return selected, [c for c in changes if c not in selected]


def cmd_plan(args: argparse.Namespace) -> int:
    selected, others = _selection(args)
    print_selection(selected, others)
    paths = [c.path for c in selected]
    print("\nChecks `run` would do")
    hooks = (
        "every hook" if args.all_hooks else "every hook except ruff-check/ruff-format"
    )
    print(f"  pre-commit              {hooks}, on the selected files")
    if any(p.endswith((".py", ".pyi")) for p in paths):
        print("  ruff-check/ruff-format  pinned ruff, judged against HEAD")
    for gate in plan_gates(paths, full=args.full):
        print(f"  {gate.name:<23} {gate.why}")
    print(
        "  scan                    secrets, never-commit paths, nested repos, large files",
    )
    for note in advisories(paths):
        print(f"Note: {note}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    selected, others = _selection(args)
    print_selection(selected, others)
    if not selected and not args.full:
        print("\nNothing selected.")
        return 0
    results = [run_pre_commit(selected, all_hooks=args.all_hooks)]
    deltas = {c.path: file_delta(c) for c in selected if not c.deleted}
    results += check_ruff(selected, deltas)
    results += [
        run_gate(gate)
        for gate in plan_gates([c.path for c in selected], full=args.full)
    ]
    findings = scan(
        selected,
        deltas,
        secret_values(parse_env_file(REPO_ROOT / ".env"), dict(os.environ)),
    )
    print("\nChecks")
    for result in results:
        print(
            f"  {result.status:<4}  {result.name:<23} {result.seconds:6.1f}s  {result.summary}",
        )
        for line in result.details:
            print(f"        {line}")
    print("\nScan")
    for severity, message in findings or [("PASS", "nothing found")]:
        print(f"  {severity:<5} {message}")
    for note in advisories([c.path for c in selected]):
        print(f"Note: {note}")
    failed = [r.name for r in results if r.status == "FAIL"]
    failed += ["scan"] if any(sev == "BLOCK" for sev, _ in findings) else []
    print(f"\nResult: {'FAIL (' + ', '.join(failed) + ')' if failed else 'PASS'}")
    return 1 if failed else 0


def cmd_message(args: argparse.Namespace) -> int:
    text = (
        sys.stdin.read()
        if args.file == "-"
        else Path(args.file).read_text(encoding="utf-8")
    )
    problems = check_message(text)
    for problem in problems:
        print(f"  - {problem}")
    print("Message: " + ("FAIL" if problems else "PASS"))
    return 1 if problems else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("plan", "show the selection and the checks; run nothing"),
        ("run", "run the checks and the scan; stage nothing"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument(
            "paths",
            nargs="*",
            help="files or directories (default: all)",
        )
        command.add_argument(
            "--staged",
            action="store_true",
            help="only what is staged",
        )
        command.add_argument(
            "--full",
            action="store_true",
            help="every offline CI gate",
        )
        command.add_argument(
            "--all-hooks",
            action="store_true",
            help="also run the ruff hooks (whole-file fixes and formatting)",
        )
    message = commands.add_parser("message", help="check a draft commit message")
    message.add_argument("file", help="message file, or - for stdin")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    handler = {"plan": cmd_plan, "run": cmd_run, "message": cmd_message}[args.command]
    try:
        return handler(args)
    except UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
