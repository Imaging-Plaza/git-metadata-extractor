"""Contracts of the architecture-explorer helper: model parsing, anchors, relink, lock."""

# Standalone stdlib discovery keeps docs checks independent of runtime/pytest deps.
# ruff: noqa: INP001, PT009, PT027

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/docs/architecture_explorer.py"

MODEL_TEXT = """window.MODEL = {
  // a comment, and a /* block */ one
  project: { name: 'Demo', intro: 'It\\'s "quoted"', },
  nodes: [
    { id: 'api', type: 'container', name: "api", path: 'src/app.py', line: 2 },
    { id: 'svc', type: 'component', name: 'svc', path: 'src/', },
    { id: 'ext', type: 'ext', name: 'GitHub', url: 'https://github.com' },
  ],
  schemas: [
    { "id": "db", "name": "DB", "path": "db/schema.sql", "line": 1 }
  ],
  entities: [
    { "id": "users", "schema": "db", "name": "users", "line": 3,
      "fields": [ { "name": "id", "line": 4 }, { "name": "email" }, { "name": "id", "line": 5 } ] }
  ]
};
"""

APP = "import os\ndef main():\n    return os.getcwd()\n"
SCHEMA = "-- schema\n\nCREATE TABLE users (\n  id SERIAL,\n  id SERIAL,\n);\n"


class ArchitectureExplorerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert SCRIPT.is_file(), "The architecture-explorer helper must exist"
        spec = importlib.util.spec_from_file_location("architecture_explorer", SCRIPT)
        cls.ae = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.ae  # dataclasses resolve their module
        spec.loader.exec_module(cls.ae)

    def setUp(self):
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.write(self.ae.MODEL, MODEL_TEXT)
        self.write("src/app.py", APP)
        self.write("db/schema.sql", SCHEMA)
        for out in self.ae.OUTPUTS:
            self.write(out, "built\r\n")

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def lock(self) -> None:
        _, _, anchors = self.ae.load_model(self.root)
        self.write(self.ae.LOCK, self.ae.render_lock(anchors, self.root, "0.1.0"))

    def states(self) -> dict[str, object]:
        _, _, anchors = self.ae.load_model(self.root)
        states = self.ae.check_anchors(anchors, self.ae.load_lock(self.root), self.root)
        return {s.anchor.key: s for s in states}

    # -- parsing -----------------------------------------------------------

    def test_parses_the_object_literal_and_records_number_spans(self):
        model, numbers = self.ae.parse_model(MODEL_TEXT)
        self.assertEqual(model["project"]["intro"], 'It\'s "quoted"')
        self.assertEqual([n["id"] for n in model["nodes"]], ["api", "svc", "ext"])
        start, end = numbers[("nodes", 0, "line")]
        self.assertEqual(MODEL_TEXT[start:end], "2")
        start, end = numbers[("entities", 0, "fields", 2, "line")]
        self.assertEqual(MODEL_TEXT[start:end], "5")

    def test_rejects_what_is_not_a_plain_literal(self):
        for text in (
            "window.MODEL = { a: `x` };",
            "window.MODEL = { a: 'x' + 'y' };",
            "window.MODEL = { a: foo() };",
            "MODEL = {};",
            "window.MODEL = { a: 1 }; extra();",
        ):
            with self.subTest(text=text), self.assertRaises(self.ae.ModelSyntaxError):
                self.ae.parse_model(text)

    def test_the_committed_model_parses(self):
        _, model, anchors = self.ae.load_model(REPO)
        self.assertTrue(model["nodes"])
        kinds = {a.key.split(":", 1)[0] for a in anchors}
        self.assertEqual(kinds, {"node", "schema", "entity", "field"})
        text = (REPO / self.ae.MODEL).read_text(encoding="utf-8")
        for anchor in anchors:
            if anchor.line is not None:
                start, end = anchor.span
                self.assertEqual(text[start:end], str(anchor.line), anchor.key)

    # -- anchors -----------------------------------------------------------

    def test_collects_nodes_schemas_entities_and_fields(self):
        _, _, anchors = self.ae.load_model(self.root)
        by_key = {a.key: a for a in anchors}
        self.assertEqual(
            list(by_key),
            [
                "node:api",
                "node:svc",
                "schema:db",
                "entity:users",
                "field:users/id",
                "field:users/id#2",
            ],
        )
        # an entity without a path inherits its schema's; fields use the entity's
        self.assertEqual(by_key["entity:users"].path, "db/schema.sql")
        self.assertEqual(by_key["field:users/id#2"].path, "db/schema.sql")
        self.assertIsNone(by_key["node:svc"].line)

    def test_without_a_lock_every_line_anchor_is_new(self):
        states = self.states()
        self.assertEqual(states["node:api"].status, "NEW")
        self.assertEqual(states["node:svc"].status, "OK")

    def test_a_fresh_lock_is_all_ok(self):
        self.lock()
        self.assertEqual({s.status for s in self.states().values()}, {"OK"})

    def test_a_shifted_line_is_moved_and_relink_fixes_only_the_number(self):
        self.lock()
        self.write("src/app.py", "# header\n# more\n" + APP)
        state = self.states()["node:api"]
        self.assertEqual((state.status, state.new_line), ("MOVED", 4))
        before = (self.root / self.ae.MODEL).read_text(encoding="utf-8")
        self.assertEqual(self.ae.cmd_relink(self.root, write=False), 0)
        self.assertEqual(
            (self.root / self.ae.MODEL).read_text(encoding="utf-8"),
            before,
        )
        self.assertEqual(self.ae.cmd_relink(self.root, write=True), 0)
        after = (self.root / self.ae.MODEL).read_text(encoding="utf-8")
        self.assertEqual(
            after,
            before.replace(
                "path: 'src/app.py', line: 2",
                "path: 'src/app.py', line: 4",
            ),
        )
        self.assertEqual({s.status for s in self.states().values()}, {"OK"})

    def test_repeated_lines_keep_their_occurrence(self):
        self.lock()
        recorded = self.ae.load_lock(self.root)["anchors"]
        self.assertEqual(
            (recorded["field:users/id#2"]["nth"], recorded["field:users/id#2"]["of"]),
            (2, 2),
        )
        self.write("db/schema.sql", "-- new first line\n" + SCHEMA)
        states = self.states()
        self.assertEqual(
            (states["field:users/id"].status, states["field:users/id"].new_line),
            ("MOVED", 5),
        )
        self.assertEqual(
            (states["field:users/id#2"].status, states["field:users/id#2"].new_line),
            ("MOVED", 6),
        )

    def test_a_third_identical_line_makes_both_ambiguous_and_relink_leaves_them(self):
        self.lock()
        # Line 5 still reads "id SERIAL," but is now the first original occurrence.
        self.write("db/schema.sql", "  id SERIAL,\n" + SCHEMA)
        states = self.states()
        self.assertEqual(states["field:users/id"].status, "AMBIGUOUS")
        self.assertEqual(states["field:users/id#2"].status, "AMBIGUOUS")
        self.ae.cmd_relink(self.root, write=True)
        after = (self.root / self.ae.MODEL).read_text(encoding="utf-8")
        self.assertIn('{ "name": "id", "line": 4 }', after)
        self.assertIn('{ "name": "id", "line": 5 }', after)
        self.assertIn(
            '"path": "db/schema.sql", "line": 2 }',
            after,
        )  # unique text: relinked
        code = self.ae.cmd_build(
            self.root,
            str(self.root / "no-plugin"),
            accept=False,
            strict=False,
        )
        self.assertEqual(code, 1)

    def test_changed_range_and_missing(self):
        self.lock()
        self.write("src/app.py", "import os\ndef run():\n    return 1\n")
        self.assertEqual(self.states()["node:api"].status, "CHANGED")
        self.write("src/app.py", "x = 1\n")
        self.assertEqual(self.states()["node:api"].status, "RANGE")
        (self.root / "src/app.py").unlink()
        self.assertEqual(self.states()["node:api"].status, "MISSING")

    def test_build_refuses_drift_before_looking_for_the_plugin(self):
        self.lock()
        self.write("src/app.py", "# header\n" + APP)
        code = self.ae.cmd_build(
            self.root,
            str(self.root / "no-plugin"),
            accept=False,
            strict=False,
        )
        self.assertEqual(code, 1)
        self.write("src/app.py", "import os\ndef run():\n    return 1\n")
        code = self.ae.cmd_build(
            self.root,
            str(self.root / "no-plugin"),
            accept=False,
            strict=False,
        )
        self.assertEqual(code, 1)
        with self.assertRaises(
            self.ae.ExplorerError,
        ):  # --accept gets as far as the plugin
            self.ae.cmd_build(
                self.root,
                str(self.root / "no-plugin"),
                accept=True,
                strict=False,
            )

    # -- lock, page, docs --------------------------------------------------

    def test_lock_is_one_anchor_per_line_and_tracks_the_page(self):
        self.lock()
        text = (self.root / self.ae.LOCK).read_text(encoding="utf-8")
        data = json.loads(text)
        self.assertEqual(data["plugin"]["version"], "0.1.0")
        for key in data["anchors"]:
            self.assertEqual(sum(f'"{key}":' in line for line in text.splitlines()), 1)
        self.assertEqual(self.ae.staleness(self.root, data), [])
        self.write(self.ae.PAGE, "built by hand\n")
        self.assertEqual(len(self.ae.staleness(self.root, data)), 1)

    def test_write_lf(self):
        path = self.root / self.ae.PAGE
        self.assertTrue(self.ae.write_lf(path))
        self.assertEqual(path.read_bytes(), b"built\n")
        self.assertFalse(self.ae.write_lf(path))

    def test_changes_map_to_exact_and_directory_anchors(self):
        _, _, anchors = self.ae.load_model(self.root)
        exact, deepest = self.ae.covering(anchors, "src/app.py")
        self.assertEqual([a.key for a in exact], ["node:api"])
        exact, deepest = self.ae.covering(anchors, "src/new.py")
        self.assertEqual((exact, deepest.key), ([], "node:svc"))
        self.assertEqual(self.ae.covering(anchors, "other/x.py"), ([], None))
        self.assertFalse(self.ae.relevant("tests/v2/test_x.py"))
        self.assertTrue(self.ae.relevant("git_metadata_extractor/app.py"))

    def test_doc_mentions_match_with_and_without_the_package_prefix(self):
        docs = {
            "a.md": "see pipeline/run.py",
            "b.md": "nothing",
            "c.md": "git_metadata_extractor/app.py",
        }
        found = self.ae.doc_mentions(
            docs,
            ["git_metadata_extractor/pipeline/run.py", "git_metadata_extractor/app.py"],
        )
        self.assertEqual(
            found,
            {
                "a.md": ["git_metadata_extractor/pipeline/run.py"],
                "c.md": ["git_metadata_extractor/app.py"],
            },
        )

    def test_plugin_discovery(self):
        def plugin(base: Path, version: str) -> Path:
            root = base / version
            (root / self.ae.SCRIPTS).mkdir(parents=True)
            (root / self.ae.SCRIPTS / "build-explorer.mjs").write_text(
                "",
                encoding="utf-8",
            )
            (root / ".claude-plugin").mkdir()
            (root / ".claude-plugin/plugin.json").write_text(
                json.dumps({"version": version}),
                encoding="utf-8",
            )
            return root

        cache = self.root / "home/.claude/plugins/cache/market" / self.ae.PLUGIN_NAME
        plugin(cache, "0.9.0")
        newest = plugin(cache, "0.10.0")
        found = self.ae.find_plugin(env={}, home=self.root / "home")
        self.assertEqual(found, newest)
        self.assertEqual(self.ae.plugin_version(found), "0.10.0")
        pinned = plugin(self.root / "elsewhere", "0.1.0")
        self.assertEqual(
            self.ae.find_plugin(env={"C4_PLUGIN_DIR": str(pinned)}, home=self.root),
            pinned,
        )
        with self.assertRaises(self.ae.ExplorerError):
            self.ae.find_plugin(env={}, home=self.root / "nobody")

    def test_sources_links_must_use_the_locked_revision(self):
        locked, old = "a" * 40, "b" * 40
        self.write(self.ae.SOURCES_LOCK, json.dumps({"revision": locked}))
        url = "https://github.com/sdsc-ordes/open-pulse-sources/blob/{}/src/app.py"
        self.assertEqual(self.ae.sources_pin(self.root, url.format(locked)), [])
        problems = self.ae.sources_pin(
            self.root,
            url.format(old) + " " + url.format(locked),
        )
        self.assertEqual(len(problems), 1)
        self.assertIn("bbbbbbbbbbbb", problems[0])

    def test_the_committed_page_is_built_from_the_committed_model(self):
        lock = self.ae.load_lock(REPO)
        self.assertEqual(
            self.ae.staleness(REPO, lock),
            [],
            "Rebuild with: python scripts/docs/architecture_explorer.py build",
        )
        _, _, anchors = self.ae.load_model(REPO)
        self.assertEqual(set(lock["anchors"]), {a.key for a in anchors})

    def test_the_explorer_is_wired_into_the_docs(self):
        self.assertEqual(self.ae.docs_wiring(REPO), [])
        text = (REPO / self.ae.MODEL).read_text(encoding="utf-8")
        self.assertEqual(self.ae.sources_pin(REPO, text), [])


if __name__ == "__main__":
    unittest.main()
