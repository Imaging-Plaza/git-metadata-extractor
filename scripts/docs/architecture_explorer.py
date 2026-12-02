#!/usr/bin/env python3
"""Keep the C4 architecture explorer in docs/architecture/explorer/ in step with the code.

  status   what drifted since the explorer was last built: every path/line anchor
           of model.js against anchors.json, the files changed since model.js was
           last committed (and the model elements and docs that point at them),
           whether the page is stale, the docs wiring, and whether links into
           open-pulse-sources name the revision in config/services/sources.lock.json
  relink   rewrite the line numbers of anchors whose line moved unambiguously
           (a dry run unless --write)
  build    rebuild index.html, architecture.ttl and architecture.jsonld with the
           c4-model-agentic-plugin, write them LF, and refresh anchors.json.
           Refuses while an anchor is moved, missing or out of range, and while
           one is changed or ambiguous unless --accept says it was reviewed
  verify   the plugin's model check and RDF round trip, SHACL conformance of the
           export (pyshacl), the anchors and the docs wiring

anchors.json records the text of the line each anchor pointed at when the page
was built, so a later run can tell a line that moved (the text is elsewhere in
the file) from one that changed (the text is gone). status and relink are
stdlib-only; build and verify need Node and the plugin, found through --plugin,
$C4_PLUGIN_DIR, or the Claude Code plugin cache under ~/.claude/plugins.
"""

# CLI messages deliberately include the offending path/value.
# ruff: noqa: TRY003, EM101, EM102, S603

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXPLORER = "docs/architecture/explorer"
MODEL = f"{EXPLORER}/model.js"
PAGE = f"{EXPLORER}/index.html"
LOCK = f"{EXPLORER}/anchors.json"
BRIEF = f"{EXPLORER}/project-brief.md"
OUTPUTS = (PAGE, f"{EXPLORER}/architecture.ttl", f"{EXPLORER}/architecture.jsonld")
OVERVIEW = "docs/architecture/overview.md"
NAV_ENTRY = "architecture/explorer/index.html"
NOT_IN_NAV_ENTRY = "architecture/explorer/project-brief.md"

PLUGIN_NAME = "c4-model-agentic-plugin"
PLUGIN_URL = "https://github.com/caviri/c4-model-agentic-plugin"
SCRIPTS = "skills/architecture-explorer/scripts"
SHAPES = "ontology/c4-shapes.ttl"
SOURCES_LOCK = "config/services/sources.lock.json"
_SOURCES_LINK = re.compile(r"open-pulse-sources/(?:blob|tree)/([0-9a-f]{7,40})/")

# Changed files under these prefixes are documentation or tests, not architecture.
IGNORED_CHANGES = (
    "docs/",
    "tests/",
    ".claude/",
    "data/",
    "AGENTS.md",
    "README.md",
    "CHANGELOG.md",
    "uv.lock",
)
# Where documentation that can go stale with the code lives.
DOC_FILES = ("AGENTS.md", "README.md", BRIEF)
DOC_GLOB = "docs/**/*.md"
PACKAGE = "git_metadata_extractor/"
TEXT_LIMIT = 200

# Anchor states. BLOCKING ones make build refuse; REVIEW ones need --accept.
OK, NEW, MOVED, AMBIGUOUS, CHANGED, RANGE, MISSING = (
    "OK",
    "NEW",
    "MOVED",
    "AMBIGUOUS",
    "CHANGED",
    "RANGE",
    "MISSING",
)
BLOCKING = (MOVED, RANGE, MISSING)
REVIEW = (CHANGED, AMBIGUOUS)


class ExplorerError(RuntimeError):
    """A precondition failed; the message says what to do."""


# ---------------------------------------------------------------------------
# model.js: a JavaScript object literal, read without Node
# ---------------------------------------------------------------------------


class ModelSyntaxError(ValueError):
    """model.js holds something other than a plain object literal."""


_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}
_LITERALS = {"true": True, "false": False, "null": None}


class _LiteralParser:
    """Parses the object literal assigned to window.MODEL.

    Accepts what JSON accepts plus comments, single quotes, unquoted keys and
    trailing commas, which is how model.js is written. Records the source span
    of every number, keyed by its path in the object, so relink can rewrite a
    line number without touching anything else in the file.
    """

    def __init__(self, text: str) -> None:
        self.s = text
        self.i = 0
        self.numbers: dict[tuple, tuple[int, int]] = {}

    def fail(self, what: str) -> ModelSyntaxError:
        line = self.s.count("\n", 0, self.i) + 1
        return ModelSyntaxError(f"model.js line {line}: {what}")

    def skip(self) -> None:
        s = self.s
        while self.i < len(s):
            if s[self.i].isspace():
                self.i += 1
            elif s.startswith("//", self.i):
                end = s.find("\n", self.i)
                self.i = len(s) if end < 0 else end
            elif s.startswith("/*", self.i):
                end = s.find("*/", self.i + 2)
                if end < 0:
                    raise self.fail("unterminated comment")
                self.i = end + 2
            else:
                return

    def expect(self, char: str) -> None:
        self.skip()
        if not self.s.startswith(char, self.i):
            raise self.fail(f"expected {char!r}")
        self.i += 1

    def value(self, path: tuple):
        self.skip()
        if self.i >= len(self.s):
            raise self.fail("unexpected end of file")
        char = self.s[self.i]
        if char == "{":
            return self.object(path)
        if char == "[":
            return self.array(path)
        if char in "'\"":
            return self.string()
        if char == "`":
            raise self.fail("template literals are not supported; use quotes")
        number = _NUMBER.match(self.s, self.i)
        if number:
            self.numbers[path] = number.span()
            self.i = number.end()
            text = number.group()
            return float(text) if any(c in text for c in ".eE") else int(text)
        ident = _IDENT.match(self.s, self.i)
        if ident and ident.group() in _LITERALS:
            self.i = ident.end()
            return _LITERALS[ident.group()]
        raise self.fail("expected a value (expressions are not supported)")

    def object(self, path: tuple) -> dict:
        self.i += 1
        out: dict = {}
        while True:
            self.skip()
            if self.s.startswith("}", self.i):
                self.i += 1
                return out
            if self.i < len(self.s) and self.s[self.i] in "'\"":
                key = self.string()
            else:
                ident = _IDENT.match(self.s, self.i)
                if not ident:
                    raise self.fail("expected a key")
                key = ident.group()
                self.i = ident.end()
            self.expect(":")
            out[key] = self.value((*path, key))
            self.skip()
            if self.s.startswith(",", self.i):
                self.i += 1
            elif not self.s.startswith("}", self.i):
                raise self.fail("expected ',' or '}'")

    def array(self, path: tuple) -> list:
        self.i += 1
        out: list = []
        while True:
            self.skip()
            if self.s.startswith("]", self.i):
                self.i += 1
                return out
            out.append(self.value((*path, len(out))))
            self.skip()
            if self.s.startswith(",", self.i):
                self.i += 1
            elif not self.s.startswith("]", self.i):
                raise self.fail("expected ',' or ']'")

    def string(self) -> str:
        s = self.s
        quote = s[self.i]
        self.i += 1
        out = []
        while True:
            if self.i >= len(s) or s[self.i] == "\n":
                raise self.fail("unterminated string")
            char = s[self.i]
            if char == quote:
                self.i += 1
                return "".join(out)
            if char != "\\":
                out.append(char)
                self.i += 1
                continue
            escape = s[self.i + 1 : self.i + 2]
            if escape == "u":
                out.append(chr(int(s[self.i + 2 : self.i + 6], 16)))
                self.i += 6
            elif escape == "x":
                out.append(chr(int(s[self.i + 2 : self.i + 4], 16)))
                self.i += 4
            elif escape == "\n":
                self.i += 2
            else:
                out.append(_ESCAPES.get(escape, escape))
                self.i += 2


def parse_model(text: str) -> tuple[dict, dict[tuple, tuple[int, int]]]:
    """Return the MODEL object and the source span of each number in it."""
    start = re.search(r"window\.MODEL\s*=\s*", text)
    if not start:
        raise ModelSyntaxError("model.js must assign window.MODEL = { ... };")
    parser = _LiteralParser(text)
    parser.i = start.end()
    if not text.startswith("{", parser.i):
        raise parser.fail("window.MODEL must be an object literal")
    model = parser.value(())
    parser.skip()
    if text.startswith(";", parser.i):
        parser.i += 1
    parser.skip()
    if parser.i != len(text):
        raise parser.fail("unexpected content after the model")
    return model, parser.numbers


# ---------------------------------------------------------------------------
# Anchors: every place model.js points into the repository
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Anchor:
    key: str
    label: str
    path: str
    line: int | None
    span: tuple[int, int] | None = None


def collect_anchors(model: dict, numbers: dict[tuple, tuple[int, int]]) -> list[Anchor]:
    """Nodes, schemas, entities and entity fields that carry a path or a line.

    A field's line is in its entity's path, an entity's path defaults to its
    schema's (the plugin's data model, references/data-model.md).
    """
    anchors: list[Anchor] = []

    def add(key: str, item: dict, where: tuple, path: str | None) -> None:
        line = item.get("line")
        if path is None and line is None:
            return
        anchors.append(
            Anchor(
                key=key,
                label=str(item.get("name") or item.get("id") or key),
                path=path or "",
                line=line if isinstance(line, int) else None,
                span=numbers.get((*where, "line")),
            ),
        )

    for index, node in enumerate(model.get("nodes") or []):
        add(f"node:{node.get('id')}", node, ("nodes", index), node.get("path"))
    schema_paths = {}
    for index, schema in enumerate(model.get("schemas") or []):
        schema_paths[schema.get("id")] = schema.get("path")
        add(
            f"schema:{schema.get('id')}",
            schema,
            ("schemas", index),
            schema.get("path"),
        )
    for index, entity in enumerate(model.get("entities") or []):
        path = entity.get("path") or schema_paths.get(entity.get("schema"))
        eid = entity.get("id")
        add(f"entity:{eid}", entity, ("entities", index), path)
        seen: dict[str, int] = {}
        for findex, field in enumerate(entity.get("fields") or []):
            if "line" not in field:
                continue
            name = str(field.get("name"))
            seen[name] = seen.get(name, 0) + 1
            suffix = f"#{seen[name]}" if seen[name] > 1 else ""
            add(
                f"field:{eid}/{name}{suffix}",
                field,
                ("entities", index, "fields", findex),
                path or "",
            )
    return anchors


@dataclass
class AnchorState:
    anchor: Anchor
    status: str
    detail: str = ""
    new_line: int | None = None


def _clip(text: str) -> str:
    text = text.strip()
    return text if len(text) <= TEXT_LIMIT else text[:TEXT_LIMIT]


class _Files:
    """Repository files as lists of lines, read once."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.cache: dict[str, list[str] | None] = {}

    def exists(self, path: str) -> bool:
        return path == "" or (self.root / path).exists()

    def lines(self, path: str) -> list[str] | None:
        if path not in self.cache:
            target = self.root / path
            if target.is_file():
                text = target.read_text(encoding="utf-8", errors="replace")
                self.cache[path] = text.splitlines()
            else:
                self.cache[path] = None
        return self.cache[path]


def check_anchor(  # noqa: PLR0911 - one return per anchor state
    anchor: Anchor,
    recorded: dict | None,
    files: _Files,
) -> AnchorState:
    """Compare one anchor with what anchors.json recorded at the last build."""
    if not files.exists(anchor.path):
        return AnchorState(anchor, MISSING, f"{anchor.path} does not exist")
    if anchor.line is None:
        return AnchorState(anchor, OK)
    lines = files.lines(anchor.path)
    if lines is None:
        return AnchorState(
            anchor,
            MISSING,
            f"{anchor.path} is not a file but has a line",
        )
    if not 1 <= anchor.line <= len(lines):
        return AnchorState(anchor, RANGE, f"line {anchor.line} > {len(lines)} lines")
    current = _clip(lines[anchor.line - 1])
    if not recorded or recorded.get("path") != anchor.path or "text" not in recorded:
        return AnchorState(anchor, NEW, "not in the last build: check the line by eye")
    expected = recorded["text"]
    matches = [n for n, text in enumerate(lines, 1) if _clip(text) == expected]
    if not matches:
        return AnchorState(anchor, CHANGED, f"was {expected!r}, now {current!r}")
    # The text was occurrence `nth` of `of` identical lines (a repeated
    # `sh:path schema:name ;`). While the count holds, the order identifies it.
    # Once the count changes, the line at the old number may hold the same text
    # and still be another occurrence: only a single match is certain.
    of = recorded.get("of", 1)
    if len(matches) == of or len(matches) == 1:
        target = (
            matches[recorded.get("nth", 1) - 1] if len(matches) == of else matches[0]
        )
        if target == anchor.line:
            return AnchorState(anchor, OK)
        return AnchorState(anchor, MOVED, f"{expected!r} is now line {target}", target)
    nearest = min(matches, key=lambda n: (abs(n - anchor.line), n))
    holds = "the line still holds it" if current == expected else f"nearest {nearest}"
    return AnchorState(
        anchor,
        AMBIGUOUS,
        f"{expected!r} was 1 of {of} identical lines, now 1 of {len(matches)}; {holds}",
        nearest,
    )


def check_anchors(anchors: list[Anchor], lock: dict, root: Path) -> list[AnchorState]:
    files = _Files(root)
    recorded = lock.get("anchors") or {}
    return [check_anchor(a, recorded.get(a.key), files) for a in anchors]


# ---------------------------------------------------------------------------
# Files: model, lock, hashes
# ---------------------------------------------------------------------------


def sha256_lf(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def write_lf(path: Path) -> bool:
    """Rewrite a text file with LF line endings; True when it changed."""
    data = path.read_bytes()
    fixed = data.replace(b"\r\n", b"\n")
    if fixed != data:
        path.write_bytes(fixed)
    return fixed != data


def load_model(root: Path) -> tuple[str, dict, list[Anchor]]:
    path = root / MODEL
    if not path.is_file():
        raise ExplorerError(f"{MODEL} not found")
    text = path.read_text(encoding="utf-8")
    model, numbers = parse_model(text)
    return text, model, collect_anchors(model, numbers)


def load_lock(root: Path) -> dict:
    path = root / LOCK
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def render_lock(anchors: list[Anchor], root: Path, plugin_version: str | None) -> str:
    """anchors.json, one anchor per line so a diff shows what was re-pointed."""
    files = _Files(root)
    rows = []
    for anchor in anchors:
        entry: dict = {"path": anchor.path}
        if anchor.line is not None:
            lines = files.lines(anchor.path) or []
            entry["line"] = anchor.line
            if 1 <= anchor.line <= len(lines):
                text = _clip(lines[anchor.line - 1])
                entry["text"] = text
                same = [n for n, other in enumerate(lines, 1) if _clip(other) == text]
                if len(same) > 1:
                    entry["nth"] = same.index(anchor.line) + 1
                    entry["of"] = len(same)
        rows.append(
            f"    {json.dumps(anchor.key)}: {json.dumps(entry, ensure_ascii=False)}",
        )
    header = {
        "about": (
            "Written by scripts/docs/architecture_explorer.py build: the line each "
            "anchor of model.js pointed at when the page was built. Do not edit."
        ),
        "plugin": {"name": PLUGIN_NAME, "version": plugin_version},
        "model_sha256": sha256_lf(root / MODEL),
        "page_sha256": sha256_lf(root / PAGE) if (root / PAGE).is_file() else None,
    }
    head = json.dumps(header, indent=2, ensure_ascii=False)[:-2]
    return head + ',\n  "anchors": {\n' + ",\n".join(rows) + "\n  }\n}\n"


def staleness(root: Path, lock: dict) -> list[str]:
    """Why the published page may not be the page model.js builds."""
    problems = []
    if not lock:
        return [f"{LOCK} is missing: run build"]
    if lock.get("model_sha256") != sha256_lf(root / MODEL):
        problems.append(f"{MODEL} changed since the last build: run build")
    page = root / PAGE
    if not page.is_file() or lock.get("page_sha256") != sha256_lf(page):
        problems.append(f"{PAGE} is not the page the last build wrote: run build")
    problems.extend(
        f"{out} is missing: run build"
        for out in OUTPUTS[1:]
        if not (root / out).is_file()
    )
    return problems


def sources_pin(root: Path, model_text: str) -> list[str]:
    """Links into open-pulse-sources must name the revision GME is tested against.

    The sources checkout under dev/ is git-ignored, so the model links its
    components by URL at the locked revision instead of by path.
    """
    lock_path = root / SOURCES_LOCK
    if not lock_path.is_file():
        return []
    revision = json.loads(lock_path.read_text(encoding="utf-8")).get("revision", "")
    stale = sorted(
        {sha for sha in _SOURCES_LINK.findall(model_text) if sha != revision},
    )
    return [
        f"{MODEL} links open-pulse-sources at {sha[:12]} but {SOURCES_LOCK} pins "
        f"{revision[:12]}: replace the revision in those URLs"
        for sha in stale
    ]


def docs_wiring(root: Path) -> list[str]:
    """The explorer is reachable from the docs site."""
    problems = []
    mkdocs = (root / "mkdocs.yml").read_text(encoding="utf-8")
    if NAV_ENTRY not in mkdocs:
        problems.append(f"mkdocs.yml nav has no {NAV_ENTRY}")
    if NOT_IN_NAV_ENTRY not in mkdocs:
        problems.append(f"mkdocs.yml not_in_nav lacks {NOT_IN_NAV_ENTRY}")
    overview = root / OVERVIEW
    if not overview.is_file() or "explorer/index.html" not in overview.read_text(
        encoding="utf-8",
    ):
        problems.append(f"{OVERVIEW} does not link explorer/index.html")
    if not (root / BRIEF).is_file():
        problems.append(f"{BRIEF} is missing")
    return problems


# ---------------------------------------------------------------------------
# Changes since the model was last committed
# ---------------------------------------------------------------------------


def _git(root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],  # noqa: S607 -- fixed Git executable
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode:
        raise ExplorerError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def model_baseline(root: Path) -> str | None:
    """The last commit that touched model.js."""
    out = _git(root, "log", "-1", "--format=%H", "--", MODEL).strip()
    return out or None


def changed_since(root: Path, base: str) -> list[tuple[str, str, str | None]]:
    """(status, path, old path) for tracked changes since base plus untracked files.

    A submodule counts only when its pinned commit moved: the ontology's
    working tree is patched on purpose (prepare_ontology.py), which is not a change.
    """
    changes: list[tuple[str, str, str | None]] = []
    diff = _git(
        root,
        "diff",
        "--name-status",
        "-M",
        "--ignore-submodules=dirty",
        base,
        "--",
    )
    for row in diff.splitlines():
        if "\t" not in row:
            continue
        status, *paths = row.split("\t")
        # A rename is "R<score>\told\tnew"; everything else "X\tpath".
        changes.append(
            (status[:1], paths[-1], paths[0] if status.startswith("R") else None),
        )
    changes.extend(
        ("?", path, None)
        for path in _git(
            root,
            "ls-files",
            "--others",
            "--exclude-standard",
        ).splitlines()
    )
    return [c for c in changes if not c[1].startswith(f"{EXPLORER}/")]


def relevant(path: str) -> bool:
    return not any(path == p or path.startswith(p) for p in IGNORED_CHANGES)


def covering(anchors: list[Anchor], path: str) -> tuple[list[Anchor], Anchor | None]:
    """Anchors on exactly this file, else the deepest directory anchor above it."""
    exact = [a for a in anchors if a.path == path]
    dirs = [a for a in anchors if a.path.endswith("/") and path.startswith(a.path)]
    deepest = max(dirs, key=lambda a: len(a.path), default=None)
    return exact, deepest


def doc_mentions(docs: dict[str, str], paths: list[str]) -> dict[str, list[str]]:
    """Which docs name which of the paths (also without the package prefix)."""
    found: dict[str, list[str]] = {}
    for doc, text in docs.items():
        for path in paths:
            short = path.removeprefix(PACKAGE)
            needles = {path, short} if "/" in short else {path}
            if any(needle in text for needle in needles):
                found.setdefault(doc, []).append(path)
    return found


def read_docs(root: Path) -> dict[str, str]:
    docs = {}
    for path in sorted(root.glob(DOC_GLOB)):
        rel = path.relative_to(root).as_posix()
        if not rel.startswith(f"{EXPLORER}/"):
            docs[rel] = path.read_text(encoding="utf-8", errors="replace")
    for rel in DOC_FILES:
        if (root / rel).is_file():
            docs[rel] = (root / rel).read_text(encoding="utf-8", errors="replace")
    return docs


# ---------------------------------------------------------------------------
# The plugin
# ---------------------------------------------------------------------------


def _version_key(path: Path) -> tuple:
    return tuple(int(p) if p.isdigit() else -1 for p in re.split(r"[.\-+]", path.name))


def find_plugin(
    explicit: str | None = None,
    env: dict[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """The plugin root: --plugin, then $C4_PLUGIN_DIR, then the newest cached version."""
    env = os.environ if env is None else env
    if explicit or env.get("C4_PLUGIN_DIR"):
        candidates = [Path(explicit or env["C4_PLUGIN_DIR"]).expanduser()]
    else:
        cache = (home or Path.home()) / ".claude" / "plugins" / "cache"
        candidates = sorted(
            cache.glob(f"*/{PLUGIN_NAME}/*"),
            key=_version_key,
            reverse=True,
        )
    for candidate in candidates:
        if (candidate / SCRIPTS / "build-explorer.mjs").is_file():
            return candidate
    tried = ", ".join(str(c) for c in candidates) or "~/.claude/plugins/cache"
    raise ExplorerError(
        f"{PLUGIN_NAME} not found ({tried}). Install it in Claude Code from "
        f"{PLUGIN_URL}, or set C4_PLUGIN_DIR to a checkout of it.",
    )


def plugin_version(plugin: Path) -> str | None:
    manifest = plugin / ".claude-plugin" / "plugin.json"
    if manifest.is_file():
        return json.loads(manifest.read_text(encoding="utf-8")).get("version")
    return None


def _node() -> str:
    node = shutil.which("node")
    if not node:
        raise ExplorerError("node is not on PATH; the plugin's scripts need Node 18+")
    return node


def _run(cmd: list[str], root: Path) -> int:
    proc = subprocess.run(
        cmd,
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    out = (proc.stdout + proc.stderr).rstrip()
    if out:
        print(out)
    return proc.returncode


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _print_states(states: list[AnchorState], *, verbose: bool) -> None:
    counts: dict[str, int] = {}
    for state in states:
        counts[state.status] = counts.get(state.status, 0) + 1
    summary = ", ".join(f"{counts[s]} {s.lower()}" for s in sorted(counts))
    print(f"Anchors: {len(states)} ({summary})")
    for state in states:
        if state.status == OK or (state.status == NEW and not verbose):
            continue
        where = (
            f"{state.anchor.path}:{state.anchor.line}"
            if state.anchor.line
            else state.anchor.path
        )
        print(f"  {state.status:<9} {state.anchor.key} [{where}] {state.detail}")
    if counts.get(NEW) and not verbose:
        print(f"  ({counts[NEW]} new anchors not listed; --verbose lists them)")


def _print_changes(root: Path, anchors: list[Anchor], base: str) -> None:
    """Files changed since base, what in the model covers them, docs naming them."""
    changes = [c for c in changed_since(root, base) if relevant(c[1])]
    label = _git(root, "log", "-1", "--format=%h %s", base).strip()
    print(f"Changes since {label}: {len(changes)} file(s)")
    for status, path, old in changes:
        exact, deepest = covering(anchors, old or path)
        print(f"  {status} {f'{old} -> {path}' if old else path}")
        if exact:
            print(f"      points here: {', '.join(a.key for a in exact)}")
        elif deepest:
            print(f"      inside {deepest.key} ({deepest.path})")
        else:
            print("      no model element covers it")
    mentioned = doc_mentions(read_docs(root), [c[2] or c[1] for c in changes])
    if mentioned:
        print("Docs that name a changed file:")
        for doc, paths in sorted(mentioned.items()):
            print(f"  {doc}: {', '.join(paths)}")


def cmd_status(root: Path, since: str | None, *, verbose: bool) -> int:
    text, _, anchors = load_model(root)
    lock = load_lock(root)
    states = check_anchors(anchors, lock, root)
    _print_states(states, verbose=verbose)
    drift = [s for s in states if s.status in (*BLOCKING, *REVIEW)]
    if any(s.status == MOVED for s in states):
        print("  -> relink --write fixes the MOVED line numbers")
    if any(s.status in REVIEW for s in states):
        print(
            "  -> check each CHANGED/AMBIGUOUS line, fix model.js where wrong, then build --accept",
        )

    stale = staleness(root, lock)
    wiring = docs_wiring(root) + sources_pin(root, text)
    for problem in stale:
        print(f"Page: {problem}")
    for problem in wiring:
        print(f"Docs: {problem}")
    if not stale:
        print("Page: built from the current model.js")
    if not wiring:
        print(
            "Docs: explorer in the nav and the overview; sources links at the locked revision",
        )

    base = since or model_baseline(root)
    if base:
        _print_changes(root, anchors, base)
    else:
        print(f"Changes: {MODEL} has no commit yet")
    return 1 if drift or stale or wiring else 0


def cmd_relink(root: Path, *, write: bool) -> int:
    text, _, anchors = load_model(root)
    states = check_anchors(anchors, load_lock(root), root)
    edits = []
    for state in states:
        if state.status == AMBIGUOUS:
            print(f"  skip  {state.anchor.key}: {state.detail} (set the line by hand)")
        if state.status != MOVED or state.anchor.span is None:
            continue
        start, end = state.anchor.span
        if text[start:end] != str(state.anchor.line):
            raise ExplorerError(
                f"{state.anchor.key}: model.js does not hold its line at the parsed span",
            )
        edits.append((start, end, state))
    for start, end, state in sorted(edits, key=lambda e: e[0], reverse=True):
        text = text[:start] + str(state.new_line) + text[end:]
    for _, _, state in edits:
        print(
            f"  {state.anchor.key}: {state.anchor.path} line {state.anchor.line} -> {state.new_line}",
        )
    if not edits:
        print("Nothing to relink.")
        return 0
    if write:
        (root / MODEL).write_bytes(text.encode("utf-8"))
        print(f"Rewrote {len(edits)} line number(s) in {MODEL}; run build next.")
    else:
        print(f"Dry run: {len(edits)} line number(s) would change; rerun with --write.")
    return 0


def cmd_build(root: Path, plugin_arg: str | None, *, accept: bool, strict: bool) -> int:
    _, _, anchors = load_model(root)
    states = check_anchors(anchors, load_lock(root), root)
    blocking = [s for s in states if s.status in BLOCKING]
    review = [s for s in states if s.status in REVIEW]
    if blocking or (review and not accept):
        _print_states([s for s in states if s.status != NEW], verbose=False)
        if blocking:
            print(
                "Refusing to build: fix the anchors above (relink --write for MOVED).",
            )
        else:
            print(
                "Refusing to build: check each CHANGED/AMBIGUOUS line, then rerun with --accept.",
            )
        return 1
    plugin = find_plugin(plugin_arg)
    cmd = [
        _node(),
        str(plugin / SCRIPTS / "build-explorer.mjs"),
        MODEL,
        PAGE,
        "--root",
        ".",
    ]
    if strict:
        cmd.append("--strict")
    print(f"Building with {PLUGIN_NAME} {plugin_version(plugin) or '?'} ({plugin})")
    code = _run(cmd, root)
    if code:
        print(
            f"build-explorer.mjs failed (exit {code}); outputs and {LOCK} left as they are.",
        )
        return code
    for out in OUTPUTS:
        if (root / out).is_file() and write_lf(root / out):
            print(f"Normalised {out} to LF")
    (root / LOCK).write_text(
        render_lock(anchors, root, plugin_version(plugin)),
        encoding="utf-8",
        newline="\n",
    )
    print(f"Wrote {LOCK} ({len(anchors)} anchors)")
    return 0


def _shacl(root: Path, plugin: Path) -> tuple[str, str]:
    try:
        from pyshacl import validate  # noqa: PLC0415
        from rdflib import Graph  # noqa: PLC0415
    except ImportError:
        return "SKIP", "pyshacl is not installed in this interpreter"
    data = Graph().parse(root / OUTPUTS[1])
    shapes = Graph().parse(plugin / SHAPES)
    conforms, _, report = validate(data, shacl_graph=shapes, inference="none")
    if conforms:
        return "PASS", f"{len(data)} triples conform to {SHAPES}"
    return "FAIL", report


def cmd_verify(root: Path, plugin_arg: str | None, *, shots: bool) -> int:
    plugin = find_plugin(plugin_arg)
    node = _node()
    results: list[tuple[str, str, str]] = []

    text, _, anchors = load_model(root)
    lock = load_lock(root)
    states = check_anchors(anchors, lock, root)
    bad = [s for s in states if s.status != OK]
    results.append(
        (
            "anchors",
            "FAIL" if bad else "PASS",
            f"{len(states) - len(bad)}/{len(states)} as built",
        ),
    )
    stale = staleness(root, lock)
    results.append(
        (
            "page",
            "FAIL" if stale else "PASS",
            "; ".join(stale) or "built from model.js",
        ),
    )
    wiring = docs_wiring(root) + sources_pin(root, text)
    results.append(
        (
            "docs wiring",
            "FAIL" if wiring else "PASS",
            "; ".join(wiring)
            or "nav, overview link, sources links at the locked revision",
        ),
    )

    print("== check-model.mjs")
    code = _run(
        [node, str(plugin / SCRIPTS / "check-model.mjs"), PAGE, "--root", "."],
        root,
    )
    results.append(("check-model", "FAIL" if code else "PASS", f"exit {code}"))
    print("== check-roundtrip.mjs")
    cmd = [node, str(plugin / SCRIPTS / "check-roundtrip.mjs"), MODEL]
    if not shots:
        cmd.append("--no-shots")
    code = _run(cmd, root)
    results.append(("round trip", "FAIL" if code else "PASS", f"exit {code}"))
    status, detail = _shacl(root, plugin)
    results.append(("shacl", status, detail))

    print("== summary")
    for name, status, detail in results:
        print(f"{status:<5} {name}: {detail}")
    return 1 if any(status == "FAIL" for _, status, _ in results) else 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root")
    sub = parser.add_subparsers(dest="command", required=True)
    status = sub.add_parser("status", help="what drifted since the last build")
    status.add_argument(
        "--since",
        help="compare changes with this ref instead of model.js's last commit",
    )
    status.add_argument("--verbose", action="store_true", help="also list NEW anchors")
    relink = sub.add_parser("relink", help="rewrite moved line numbers in model.js")
    relink.add_argument("--write", action="store_true", help="apply (default: dry run)")
    build = sub.add_parser(
        "build",
        help="rebuild the page and RDF, refresh anchors.json",
    )
    build.add_argument(
        "--plugin",
        help=f"{PLUGIN_NAME} root (default: $C4_PLUGIN_DIR or the plugin cache)",
    )
    build.add_argument(
        "--accept",
        action="store_true",
        help="CHANGED/AMBIGUOUS anchor lines were reviewed and are right",
    )
    build.add_argument(
        "--strict",
        action="store_true",
        help="fail on the plugin's warnings too",
    )
    verify = sub.add_parser(
        "verify",
        help="model check, round trip, SHACL, docs wiring",
    )
    verify.add_argument("--plugin", help=f"{PLUGIN_NAME} root")
    verify.add_argument(
        "--shots",
        action="store_true",
        help="include the round trip's screenshots (Chrome/Edge)",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.command == "status":
            return cmd_status(root, args.since, verbose=args.verbose)
        if args.command == "relink":
            return cmd_relink(root, write=args.write)
        if args.command == "build":
            return cmd_build(root, args.plugin, accept=args.accept, strict=args.strict)
        return cmd_verify(root, args.plugin, shots=args.shots)
    except (ExplorerError, ModelSyntaxError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
