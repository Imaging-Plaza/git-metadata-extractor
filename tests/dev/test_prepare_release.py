"""The release helper must bump exactly what CI reads, and predict the notes CI publishes."""

# Runs under `python -m unittest discover -s tests/dev` before any dependency is installed.
# ruff: noqa: INP001, PT009, PT027

import unittest

from scripts.dev import prepare_release as pr

CHANGELOG = """# Changelog

## [Unreleased]

### Added

- **New thing.**

### Fixed

- One fix.
- Another fix.

## [3.0.0] — 2026-07-29

Summary.

### Removed

- Old API.

## [3.0.0rc1] — candidate

- Candidate entry.
"""


class VersionTests(unittest.TestCase):
    def test_ordering_follows_pep_440(self):
        ordered = [
            "3.0.0",
            "3.1.0.dev1",
            "3.1.0a1",
            "3.1.0b2",
            "3.1.0rc1",
            "3.1.0",
            "3.1.0.post1",
            "3.1.1",
        ]
        shuffled = [ordered[i] for i in (5, 2, 7, 0, 4, 1, 6, 3)]
        self.assertEqual(sorted(shuffled, key=pr.version_key), ordered)
        self.assertLess(pr.version_key("2.1.0rc1"), pr.version_key("2.1.0"))

    def test_invalid_versions_are_refused(self):
        for bad in ("3.1", "v3.1.0", "3.1.0-rc1", "latest"):
            with self.assertRaises(pr.ReleaseError):
                pr.version_key(bad)

    def test_prerelease_and_next_versions(self):
        self.assertTrue(pr.is_prerelease("0.2.0.dev2"))
        self.assertTrue(pr.is_prerelease("3.1.0rc1"))
        self.assertFalse(pr.is_prerelease("3.1.0"))
        self.assertEqual(
            pr.next_versions("3.0.0"),
            {"patch": "3.0.1", "minor": "3.1.0", "major": "4.0.0"},
        )
        self.assertEqual(pr.next_versions("3.1.0rc1"), {"final": "3.1.0"})


class FileTests(unittest.TestCase):
    def test_project_version_is_read_and_set_as_ci_reads_it(self):
        pyproject = (
            '[project]\nname = "x"\nversion = "3.0.0"\n\n[tool.x]\nversion_file = "y"\n'
        )
        self.assertEqual(pr.project_version(pyproject), "3.0.0")
        self.assertIn('version = "3.1.0"\n', pr.set_project_version(pyproject, "3.1.0"))

    def test_a_second_version_line_would_break_ci(self):
        with self.assertRaises(pr.ReleaseError):
            pr.project_version('version = "1"\nversion = "2"\n')

    def test_lock_entry_only_for_this_package_and_keeps_crlf(self):
        lock = (
            '[[package]]\r\nname = "other"\r\nversion = "3.0.0"\r\n\r\n'
            '[[package]]\r\nname = "git-metadata-extractor"\r\nversion = "3.0.0"\r\n'
        )
        updated = pr.set_lock_version(lock, "3.1.0")
        self.assertEqual(pr.lock_version(updated), "3.1.0")
        self.assertIn('name = "other"\r\nversion = "3.0.0"', updated)
        self.assertEqual(updated.count("\r\n"), lock.count("\r\n"))


class ChangelogTests(unittest.TestCase):
    def test_rotation_dates_the_unreleased_entries(self):
        rotated = pr.rotate(CHANGELOG, "3.1.0", "2026-12-02")
        self.assertIn(
            "## [Unreleased]\n\n## [3.1.0] — 2026-12-02\n\n### Added",
            rotated,
        )
        self.assertEqual(pr.entries(pr.section(rotated, "## [Unreleased]")), {})
        self.assertEqual(
            pr.entries(pr.section(rotated, "## [3.1.0]")),
            {"Added": 1, "Fixed": 2},
        )

    def test_rotation_keeps_crlf(self):
        rotated = pr.rotate(CHANGELOG.replace("\n", "\r\n"), "3.1.0", "2026-12-02")
        self.assertNotIn("\n", rotated.replace("\r\n", ""))

    def test_ci_extraction_matches_a_section_placed_first(self):
        rotated = pr.rotate(CHANGELOG, "3.1.0", "2026-12-02")
        self.assertEqual(
            pr.ci_release_notes(rotated, "3.1.0"),
            pr.section(rotated, "## [3.1.0]"),
        )

    def test_ci_extraction_falls_back_to_an_older_section(self):
        # The awk pattern is a character class, so 3.1.0 "matches" the 3.0.0 heading.
        notes = pr.ci_release_notes(CHANGELOG, "3.1.0")
        self.assertTrue(notes.startswith("## [3.0.0] — 2026-07-29"))

    def test_findings_before_bump(self):
        findings = pr.changelog_findings(
            CHANGELOG,
            "3.1.0",
            bumped=False,
            date="2026-12-02",
        )
        self.assertEqual(
            findings,
            [("PASS", "CHANGELOG carries 3.1.0: 1 Added, 2 Fixed")],
        )

    def test_a_prerelease_would_publish_the_unreleased_section(self):
        # "Unreleased" contains an "r", one of the characters of 3.1.0rc1.
        rotated = pr.rotate(CHANGELOG, "3.1.0rc1", "2026-12-02")
        self.assertTrue(
            pr.ci_release_notes(rotated, "3.1.0rc1").startswith("## [Unreleased]"),
        )
        findings = pr.changelog_findings(
            CHANGELOG,
            "3.1.0rc1",
            bumped=False,
            date="2026-12-02",
        )
        self.assertEqual(findings[0][0], "BLOCK")
        self.assertIn("## [Unreleased]", findings[0][1])

    def test_empty_unreleased_and_existing_section_block(self):
        rotated = pr.rotate(CHANGELOG, "3.1.0", "2026-12-02")
        severities = [
            s
            for s, _ in pr.changelog_findings(rotated, "3.2.0", bumped=False, date="x")
        ]
        self.assertIn("BLOCK", severities)
        existing = pr.changelog_findings(CHANGELOG, "3.0.0", bumped=False, date="x")
        self.assertTrue(any("already has" in message for _, message in existing))

    def test_findings_after_bump(self):
        rotated = pr.rotate(CHANGELOG, "3.1.0", "2026-12-02")
        findings = pr.changelog_findings(
            rotated,
            "3.1.0",
            bumped=True,
            date="2026-12-02",
        )
        self.assertEqual(findings[0][0], "PASS")


class SourcesPairingTests(unittest.TestCase):
    def test_stable_release_needs_stable_sources(self):
        self.assertEqual(pr.sources_findings("3.1.0", "0.2.0.dev2")[0][0], "BLOCK")
        self.assertEqual(pr.sources_findings("3.1.0rc1", "0.2.0.dev2")[0][0], "PASS")
        self.assertEqual(pr.sources_findings("3.1.0", "0.2.0")[0][0], "PASS")


if __name__ == "__main__":
    unittest.main()
