"""The dev-instance helper must keep secrets out of output and honour `.env` precedence."""

# Runs under `python -m unittest discover -s tests/dev` before any dependency is installed.
# ruff: noqa: INP001, PT009, S106

import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.dev import instance


class EnvFileTests(unittest.TestCase):
    def parse(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(text, encoding="utf-8")
            return instance.parse_env_file(path)

    def test_comments_quotes_export_and_inline_comments(self):
        values = self.parse(
            "# comment\n\nexport A=1\nB='two words'\nC=\"x # not a comment\"\n"
            "D=value # trailing\nE=\nnot a pair\n",
        )
        self.assertEqual(
            values, {"A": "1", "B": "two words", "C": "x # not a comment", "D": "value", "E": ""},
        )

    def test_missing_file_is_empty(self):
        self.assertEqual(instance.parse_env_file(Path("does-not-exist.env")), {})


class ResolutionTests(unittest.TestCase):
    def test_process_environment_wins_over_dotenv(self):
        with mock.patch.dict(os.environ, {"GME_GITHUB_TOKEN": "from-process"}):
            self.assertEqual(
                instance.resolve_env("GME_GITHUB_TOKEN", {"GME_GITHUB_TOKEN": "from-file"}),
                "from-process",
            )

    def test_missing_names_reports_names_only(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(instance.missing_names(("A", "B"), {"A": "set", "B": "  "}), ["B"])

    def test_gimie_gets_one_token_from_a_pool(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(instance.single_github_token({"GME_GITHUB_TOKEN": " t1 , t2"}), "t1")
            self.assertEqual(
                instance.single_github_token({"GME_GITHUB_TOKEN": "t1,t2", "GIMIE_ACCESS_TOKEN": "g"}),
                "g",
            )


class ServerConfigTests(unittest.TestCase):
    def test_command_reload_watches_only_the_package(self):
        command = instance.server_command("py", "127.0.0.1", 1234, reload=True)
        self.assertEqual(command[:4], ["py", "-m", "uvicorn", "git_metadata_extractor.app:app"])
        self.assertIn("--reload-dir", command)
        self.assertNotIn("--reload", instance.server_command("py", "h", 1, reload=False))

    def test_env_precedence_dotenv_then_process_then_mode(self):
        env = instance.server_env(
            {"SHARED": "process", "V2_USE_MOCK_PROVIDERS": "false"},
            mode="mock",
            api_token="ephemeral",
            gimie_url=None,
            dotenv={"SHARED": "file", "ONLY_FILE": "file", "API_TOKEN": "file-token"},
        )
        self.assertEqual(env["SHARED"], "process")
        self.assertEqual(env["ONLY_FILE"], "file")
        self.assertEqual(env["V2_USE_MOCK_PROVIDERS"], "true")
        self.assertEqual(env["API_TOKEN"], "ephemeral")
        self.assertNotIn("GIMIE_API_URL", env)
        self.assertTrue(env["V2_PROVIDER_CACHE_PATH"].endswith(str(Path("mock") / "providers.db")))

    def test_live_mode_points_at_the_sidecar_and_keeps_env_token(self):
        env = instance.server_env(
            {}, mode="live", api_token=None, gimie_url="http://127.0.0.1:7000",
            dotenv={"API_TOKEN": "file-token"},
        )
        self.assertEqual(env["V2_USE_MOCK_PROVIDERS"], "false")
        self.assertEqual(env["GIMIE_API_URL"], "http://127.0.0.1:7000")
        self.assertEqual(env["API_TOKEN"], "file-token")
        self.assertIn(str(Path("live") / "providers.db"), env["V2_PROVIDER_CACHE_PATH"])

    def test_effective_flags_mark_code_defaults(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            flags = instance.effective_flags({"V2_SOURCE_MODE": "snapshot"})
        self.assertEqual(flags["V2_SOURCE_MODE"], "snapshot")
        # The code default serves fixtures; preflight must make that visible.
        self.assertEqual(flags["V2_USE_MOCK_PROVIDERS"], "true (default)")

    def test_published_sources_image_needs_no_checkout(self):
        lock = json.loads(instance.SOURCES_LOCK.read_text(encoding="utf-8"))
        image = "ghcr.io/sdsc-ordes/open-pulse-sources:"
        paired = {"SOURCES_IMAGE": image + lock["version"]}
        stale = {"SOURCES_IMAGE": image + "0.1.2"}
        clean_env = mock.patch.dict(os.environ, {}, clear=True)
        with clean_env, mock.patch.object(instance.subprocess, "run") as run:
            status, check, _ = instance.sources_row(paired)
            other = instance.sources_row(stale)
        run.assert_not_called()
        self.assertEqual((status, check), ("ok", "sources image"))
        self.assertEqual(other[0], "warn")

    def test_local_sources_image_checks_the_checkout(self):
        result = mock.Mock(returncode=1, stdout="", stderr="checkout missing")
        clean_env = mock.patch.dict(os.environ, {}, clear=True)
        fake_run = mock.patch.object(instance.subprocess, "run", return_value=result)
        with clean_env, fake_run as run:
            row = instance.sources_row({})
        run.assert_called_once()
        self.assertEqual(row, ("FAIL", "sources checkout vs lock", "checkout missing"))

    def test_public_state_never_contains_the_token(self):
        state = {"pid": 1, "api_token": "secret", "api_url": "http://x"}
        self.assertNotIn("api_token", instance.public_state(state))
        self.assertNotIn("secret", repr(instance.public_state(state)))


class HelperTests(unittest.TestCase):
    def test_busy_port_is_detected(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            port = sock.getsockname()[1]
            self.assertFalse(instance.port_is_free("127.0.0.1", port))

    def test_slug(self):
        self.assertEqual(instance.slug_for("https://github.com/sdsc-ordes/gimie"), "sdsc-ordes--gimie")
        self.assertEqual(instance.slug_for("github.com/octocat"), "octocat")

    def test_summary_counts_types_and_validations(self):
        summary = instance.summarize_result({
            "source_url": "https://github.com/o/r",
            "output": {"@graph": [{"@type": "schema:Person"}, {"@type": "schema:Person"},
                                  {"@type": ["pulse:Contribution"]}]},
            "warnings": ["a", "b"],
            "stats": {"run_id": "r1", "duration_ms": 5},
            "run_report": {"status": "completed", "validations": [
                {"name": "shacl_gate", "status": "passed", "violations": 0, "warnings": 0, "extra": 1},
            ]},
        })
        self.assertEqual(summary["entities_by_type"], {"schema:Person": 2, "pulse:Contribution": 1})
        self.assertEqual(summary["warnings"], 2)
        self.assertEqual(summary["validations"][0], {
            "name": "shacl_gate", "status": "passed", "violations": 0, "warnings": 0,
        })
        self.assertEqual(summary["substrate_graphs"], 0)


if __name__ == "__main__":
    unittest.main()
