"""A repository's license comes from the most exact evidence available.

Over 100 repositories (2026-12-02) 28 came out without `schema:license`
because GitHub answered `NOASSERTION` for a license file it could not
classify. That non-empty string hid GIMIE's own match of the file, which
found one for 7 of them, and nothing read the identifier maintainers declare
in CITATION.cff (3 of them).
"""

from __future__ import annotations

import asyncio
import textwrap
from typing import Any

import pytest

from git_metadata_extractor.agents import ProviderSet, RepositoryAgentV2
from git_metadata_extractor.agents.rule_based.repository_agent import (
    _select_license_url,
)
from git_metadata_extractor.providers import github_provider
from git_metadata_extractor.providers.mock_github import MockGitHubProvider

SPDX = "https://spdx.org/licenses/{}.html"


@pytest.mark.parametrize(
    ("block", "declared", "expected"),
    [
        pytest.param(
            {"spdx_id": "MIT", "detected_spdx_id": "Apache-2.0"},
            "BSD-3-Clause",
            "MIT",
            id="github-exact-match-wins",
        ),
        pytest.param(
            {"spdx_id": "NOASSERTION", "detected_spdx_id": "LGPL-2.1-only"},
            "LGPL-2.1-or-later",
            "LGPL-2.1-or-later",
            id="declared-beats-text-match",
        ),
        pytest.param(
            {"spdx_id": "NOASSERTION", "detected_spdx_id": "Zlib"},
            None,
            "Zlib",
            id="text-match-when-github-cannot-classify",
        ),
        pytest.param(
            {"spdx_id": None, "detected_spdx_id": "MIT"},
            "see LICENSE file",
            "MIT",
            id="free-text-declaration-is-not-an-identifier",
        ),
        pytest.param(
            {"spdx_id": "NOASSERTION", "detected_spdx_id": "https://example.org/eula"},
            "MIT OR Apache-2.0",
            None,
            id="no-identifier-anywhere",
        ),
        pytest.param({}, None, None, id="nothing-known"),
    ],
)
def test_the_license_follows_the_evidence_order(
    block: dict[str, Any],
    declared: str | None,
    expected: str | None,
) -> None:
    citation_cff = {"license": declared} if declared else None

    selected = _select_license_url(block, citation_cff)

    assert selected == (SPDX.format(expected) if expected else None)


def test_the_agent_reads_the_license_declared_in_citation_cff() -> None:
    cff = textwrap.dedent(
        """
        cff-version: 1.2.0
        message: Cite this software.
        title: deal.II
        license: LGPL-2.1-or-later
        authors:
          - name: The deal.II authors
        """,
    )
    metadata = {
        "name": "dealii",
        "full_name": "dealii/dealii",
        "owner": {"login": "dealii", "type": "Organization"},
        "created_at": "2020-01-01T00:00:00Z",
        "license": {"spdx_id": "NOASSERTION", "detected_spdx_id": "LGPL-2.1-only"},
        "fork": False,
        "source": {"full_name": None},
    }

    result = asyncio.run(
        RepositoryAgentV2().run(
            {
                "full_name": "dealii/dealii",
                "repository_context": {
                    "full_name": "dealii/dealii",
                    "metadata": metadata,
                    "contributors": [],
                    "languages": {"C++": 1},
                    "aux_files": {"CITATION.cff": cff},
                },
            },
            ProviderSet(github=MockGitHubProvider()),
        ),
    )

    assert result.data["schema:license"] == SPDX.format("LGPL-2.1-or-later")


def test_the_provider_keeps_gimies_match_beside_noassertion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = github_provider.RealGitHubProvider()
    # The shape GIMIE returned for madler/zlib on 2026-12-02.
    node = {
        "@id": "https://github.com/madler/zlib",
        "@type": "http://schema.org/SoftwareSourceCode",
        "http://schema.org/name": "madler/zlib",
        "http://schema.org/license": [{"@id": "https://spdx.org/licenses/Zlib.html"}],
    }
    rest = {"license": {"spdx_id": "NOASSERTION", "name": "Other", "url": None}}
    monkeypatch.setattr(provider, "_get_repository_node", lambda _: node)
    monkeypatch.setattr(provider, "_get_repository_rest_metadata", lambda _: rest)

    license_block = provider.get_repository("madler/zlib")["license"]

    assert license_block["spdx_id"] == "NOASSERTION"
    assert license_block["detected_spdx_id"] == "Zlib"
