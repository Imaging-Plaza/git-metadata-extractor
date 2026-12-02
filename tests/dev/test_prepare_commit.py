"""The commit-preparation helper must judge only the change, and never echo a secret."""

# Runs under `python -m unittest discover -s tests/dev` before any dependency is installed.
# ruff: noqa: INP001, PT009, PT027

import re
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from scripts.dev import prepare_commit as pc

STATUS = (
    "M  staged.py\0 M docs/page.md\0?? new/file.py\0R  moved.py\0old.py\0D  gone.py\0"
)


def versions(name):
    if name == "absent-tool":
        raise pc.importlib.metadata.PackageNotFoundError(name)
    return "1.0"


class SelectionTests(unittest.TestCase):
    def test_porcelain_codes_renames_and_flags(self):
        changes = pc.parse_status(STATUS)
        self.assertEqual(
            [(c.code, c.path) for c in changes],
            [
                ("M ", "staged.py"),
                (" M", "docs/page.md"),
                ("??", "new/file.py"),
                ("R ", "moved.py"),
                ("D ", "gone.py"),
            ],
        )
        self.assertEqual(changes[3].origin, "old.py")
        self.assertTrue(changes[2].new)
        self.assertFalse(changes[0].new)
        self.assertTrue(changes[4].deleted)

    def test_paths_narrow_the_selection(self):
        changes = pc.parse_status(STATUS)
        docs = pc.select(changes, [str(pc.REPO_ROOT / "docs")])
        self.assertEqual([c.path for c in docs], ["docs/page.md"])
        self.assertEqual(len(pc.select(changes, [str(pc.REPO_ROOT)])), len(changes))

    def test_staged_drops_worktree_only_and_untracked(self):
        staged = pc.select(pc.parse_status(STATUS), staged=True)
        self.assertEqual([c.path for c in staged], ["staged.py", "moved.py", "gone.py"])

    def test_path_outside_the_repository_is_refused(self):
        with self.assertRaises(pc.UsageError):
            pc.select([], [str(pc.REPO_ROOT.parent)])


class DiffTests(unittest.TestCase):
    def test_added_ranges_and_lines(self):
        diff = (
            "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n"
            "@@ -3 +3 @@\n-old\n+new\n"
            "@@ -10,2 +9,0 @@\n-gone\n-gone too\n"
            "@@ -20,0 +20,2 @@\n+++counter\n+second\n"
        )
        ranges, lines = pc.parse_diff(diff)
        self.assertEqual(ranges, [(3, 3), (20, 21)])
        # A pure deletion adds nothing; an added line may itself start with "++".
        self.assertEqual(lines, {3: "new", 20: "++counter", 21: "second"})


class RuffJudgementTests(unittest.TestCase):
    def violation(self, row, code="F401"):
        return pc.Violation("x.py", row, code, "message")

    def test_new_file_owns_every_violation(self):
        found = [self.violation(1), self.violation(9, "E711")]
        self.assertEqual(pc.introduced(found, None, set()), found)

    def test_existing_file_reports_changed_lines_and_rising_counts(self):
        current = [
            self.violation(5),
            self.violation(40, "PLR2004"),
            self.violation(41, "C901"),
        ]
        head = Counter({"F401": 1, "PLR2004": 0, "C901": 1})
        # Row 5 is unchanged and F401 did not rise; PLR2004 rose; C901 sits on a changed line.
        self.assertEqual(
            [v.code for v in pc.introduced(current, head, {41})],
            ["PLR2004", "C901"],
        )

    def test_violation_paths_are_repo_relative(self):
        output = (
            '[{"filename": "'
            + str(pc.REPO_ROOT / "scripts" / "dev" / "x.py").replace("\\", "\\\\")
            + '", "location": {"row": 3}, "code": null, "message": "SyntaxError"}]'
        )
        self.assertEqual(
            pc.parse_violations(output),
            [pc.Violation("scripts/dev/x.py", 3, "syntax-error", "SyntaxError")],
        )


class PlanTests(unittest.TestCase):
    def names(self, *paths, full=False):
        return [gate.name for gate in pc.plan_gates(list(paths), full=full)]

    def test_schema_edit_checks_models_and_runs_the_suite(self):
        names = self.names(
            "git_metadata_extractor/schema/json/strict/person.schema.json",
        )
        self.assertEqual(names, ["v2-models-check", "tests-v2"])

    def test_docs_and_mapping_and_lock(self):
        self.assertEqual(self.names("docs/index.md"), ["tests-docs", "docs-build"])
        self.assertIn(
            "mapping-check",
            self.names("git_metadata_extractor/mapping/config/x.yaml"),
        )
        self.assertEqual(
            self.names("config/services/sources.lock.json"),
            ["tests-v2", "tests-dev", "sources-check"],
        )

    def test_ontology_patch_runs_both_generators(self):
        names = self.names("ontology/patches/11-new.patch")
        self.assertEqual(names[:2], ["ontology-prepare-check", "ontology-models-check"])

    def test_agent_tooling_alone_needs_no_gate(self):
        self.assertEqual(self.names(".claude/skills/x/SKILL.md", "AGENTS.md"), [])

    def test_full_runs_every_gate(self):
        self.assertEqual(len(self.names(full=True)), len({g.name for _, g in pc.GATES}))

    def test_advisories_for_what_cannot_run_here(self):
        self.assertEqual(len(pc.advisories(["tools/image/Dockerfile"])), 1)
        self.assertEqual(pc.advisories(["git_metadata_extractor/app.py"]), [])


class PreCommitTests(unittest.TestCase):
    def test_fixers_are_told_apart_from_failures(self):
        output = (
            "trim trailing whitespace.....Failed\n- hook id: trailing-whitespace\n"
            "- exit code: 1\n- files were modified by this hook\n\nFixing a.py\n\n"
            "check yaml.....Failed\n- hook id: check-yaml\n- exit code: 1\n\nbad.yaml: error\n"
        )
        self.assertEqual(
            pc.hook_outcomes(output),
            (["trailing-whitespace"], ["check-yaml"]),
        )

    def test_fix_to_an_untracked_file_counts_as_a_fix(self):
        # pre-commit sees edits through `git diff`, so it stays silent about untracked files.
        output = (
            "trim trailing whitespace.....Failed\n- hook id: trailing-whitespace\n"
            "- exit code: 1\n\nFixing notes.md\n"
        )
        self.assertEqual(pc.hook_outcomes(output), (["trailing-whitespace"], []))

    def test_failure_lines_drop_passing_hooks(self):
        output = "check yaml.....Passed\ncheck xml.....Skipped\ncheck json.....Failed\n"
        self.assertEqual(pc.hook_failure_lines(output), ["check json.....Failed"])


class GateOutputTests(unittest.TestCase):
    def test_test_failures_are_capped_and_keep_the_summary(self):
        lines = [f"ERROR tests/v2/test_{n}.py::t" for n in range(14)]
        lines.append("== 14 errors in 1.0s ==")
        details = pc.failure_details(lines)
        self.assertEqual(len(details), pc.FAILURES_SHOWN + 2)
        self.assertEqual(details[-2:], ["... and 4 more", "14 errors in 1.0s"])

    def test_other_failures_show_the_tail(self):
        self.assertEqual(pc.failure_details(["a", "b"]), ["a", "b"])

    def test_pins_are_compared_with_installed_versions(self):
        pyproject = 'dev = ["codegen-tool==1.0", "absent-tool==2.0", "free>=3"]'
        with mock.patch.object(pc.importlib.metadata, "version", side_effect=versions):
            found = pc.pin_mismatches(
                ("codegen-tool", "absent-tool", "free"),
                pyproject,
            )
        self.assertEqual(found, ["absent-tool not installed (pinned 2.0)"])

    def test_gates_see_the_interpreters_scripts_first(self):
        env = pc.gate_env(pc.Check("x", (), "", env=(("PYTHONPATH", "."),)))
        self.assertTrue(env["PATH"].startswith(str(Path(pc.PY).parent)))
        self.assertEqual(env["PYTHONPATH"], ".")


class RepositoryConfigTests(unittest.TestCase):
    def test_ruff_hooks_use_the_dev_pin_and_the_ids_the_helper_skips(self):
        # An older hook could not parse pyproject.toml's ruff rules at all.
        config = (pc.REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
        pyproject = (pc.REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        rev = re.search(r"ruff-pre-commit\s*\n\s*rev:\s*v?(\S+)", config)
        self.assertEqual(rev[1], dict(pc.PIN.findall(pyproject))["ruff"])
        for hook in pc.RUFF_HOOKS:
            self.assertIn(f"- id: {hook}\n", config)


class ScanTests(unittest.TestCase):
    def scan(self, path, lines, secrets=None, code="??"):
        change = pc.Change(path, code[0], code[1])
        return pc.scan([change], {path: ([], lines)}, secrets or {})

    def test_never_commit_paths(self):
        self.assertEqual(self.scan(".env", {})[0][0], "BLOCK")
        self.assertEqual(self.scan("data/explain/x.html", {})[0][0], "BLOCK")
        self.assertEqual(self.scan(".env.example", {}), [])
        self.assertEqual(self.scan(".claude/settings.json", {}), [])

    def test_token_formats(self):
        token = (
            "ghp_" + "A1b2" * 9
        )  # assembled, so this file never holds a token literal
        findings = self.scan("x.py", {7: f"TOKEN = '{token}'"}, code=" M")
        self.assertEqual(findings, [("BLOCK", "x.py:7: looks like a GitHub token")])

    def test_environment_values_are_reported_by_name_only(self):
        value = "not-a-real-but-long-value"
        findings = self.scan(
            "x.py",
            {3: f"url = 'https://h/?k={value}'"},
            {value: "API_TOKEN"},
        )
        self.assertEqual(
            findings,
            [("BLOCK", "x.py:3: contains the value of API_TOKEN")],
        )
        self.assertNotIn(value, repr(findings))

    def test_secret_values_filter_names_lengths_and_pools(self):
        values = pc.secret_values(
            {
                "GME_GITHUB_TOKEN": "first-token-1234, second-token-5678",
                "API_TOKEN": "short",
            },
            {"PATH": "a-long-non-secret-value", "OPENAI_API_KEY": "abcdefghijklmnop"},
        )
        self.assertEqual(
            values,
            {
                "first-token-1234": "GME_GITHUB_TOKEN",
                "second-token-5678": "GME_GITHUB_TOKEN",
                "abcdefghijklmnop": "OPENAI_API_KEY",
            },
        )


class MessageTests(unittest.TestCase):
    def test_clean_message_passes(self):
        text = "Add a commit-preparation skill\n\nIt runs the hooks and the gates.\n"
        self.assertEqual(pc.check_message(text), [])

    def test_a_colon_subject_alone_is_not_a_trailer(self):
        self.assertEqual(pc.check_message("Docs: explain the substrate\n"), [])

    def test_attribution_and_trailers_are_refused(self):
        problems = pc.check_message(
            "Fix it\n\nBody.\n\nCo-Authored-By: Someone <a@b.c>\n",
        )
        self.assertEqual(len(problems), 2)
        self.assertIn("Co-Authored-By", problems[1])

    def test_last_paragraph_that_looks_like_a_trailer(self):
        problems = pc.check_message("Fix it\n\nBody.\n\nNote: also covers the cache\n")
        self.assertEqual(len(problems), 1)
        self.assertIn("Note", problems[0])

    def test_subject_length_blank_line_and_empty(self):
        self.assertEqual(len(pc.check_message("x" * 80 + "\nno blank line\n")), 2)
        self.assertEqual(pc.check_message("\n\n"), ["the message is empty"])


if __name__ == "__main__":
    unittest.main()
