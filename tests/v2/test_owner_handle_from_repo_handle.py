"""Regression tests for the owner-handle parser.

The URL form used to yield the scheme fragment `'https:'`, which cascaded into
46 SHACL violations across the 120-URL baseline corpus — see
`tests/v2/corpus/BASELINE_FINDINGS.md` for the full chain.
"""

from __future__ import annotations

import pytest

from git_metadata_extractor.pipeline.stages.models import AssembledOutput
from git_metadata_extractor.pipeline.stages.ownership_check import (
    _extract_owner_from_repo_handle,
    emit_fork_parent_stubs,
)


@pytest.mark.parametrize(
    ("handle", "expected"),
    [
        # The form 90 of 95 corpus repositories actually carry.
        ("https://github.com/LIONS-EPFL/ELLE", "LIONS-EPFL"),
        ("http://github.com/LIONS-EPFL/ELLE", "LIONS-EPFL"),
        ("https://www.github.com/LIONS-EPFL/ELLE", "LIONS-EPFL"),
        # Case in the prefix must not affect the preserved owner casing.
        ("HTTPS://GitHub.com/LIONS-EPFL/ELLE", "LIONS-EPFL"),
        # The bare form the other 5 carry.
        ("HippolyteKarakostas/galaxy2galaxy", "HippolyteKarakostas"),
        # Surrounding whitespace and trailing path noise.
        ("  https://github.com/octocat/hello  ", "octocat"),
        ("https://github.com/octocat/hello/tree/main", "octocat"),
        ("https://github.com//octocat/hello", "octocat"),
    ],
)
def test_extracts_owner_from_both_handle_forms(handle: str, expected: str) -> None:
    assert _extract_owner_from_repo_handle(handle) == expected


@pytest.mark.parametrize(
    "handle",
    [
        # Owner-only URL: no repo segment, so not a repository handle.
        "https://github.com/octocat",
        "https://github.com/octocat/",
        # A bare login is not `<owner>/<repo>` either.
        "octocat",
        "",
        "   ",
        None,
        123,
        {"@id": "https://github.com/octocat/hello"},
    ],
)
def test_returns_none_when_there_is_no_owner_repo_pair(handle: object) -> None:
    assert _extract_owner_from_repo_handle(handle) is None


def test_url_path_is_parsed_for_any_host() -> None:
    """Host-agnostic on purpose — GitLab handles are coming in phase 4.

    Parsing the path rather than stripping a known github prefix means a
    non-GitHub URL also yields its first path segment instead of `'https:'`.
    """
    assert _extract_owner_from_repo_handle("https://gitlab.com/a/b") == "a"
    assert _extract_owner_from_repo_handle("https://gitlab.epfl.ch/grp/sub/proj") == "grp"
    assert _extract_owner_from_repo_handle("https://example.org/a/b") == "a"


@pytest.mark.parametrize("owner_type", [None, "org:Organization", "schema:Person"])
def test_fork_parent_stub_preserves_reference_without_inferring_author(
    owner_type: str | None,
) -> None:
    owner_id = "https://github.com/AlexsLemonade"
    parent_id = "https://github.com/AlexsLemonade/OpenPBTA-analysis"
    fork = {
        "id": "https://github.com/d3b-center/OpenPedCan-analysis",
        "type": "schema:SoftwareSourceCode",
        "pulse:isForkOf": {"@id": parent_id},
    }
    related = [] if owner_type is None else [{"id": owner_id, "type": owner_type}]

    assembled, _ = emit_fork_parent_stubs(
        AssembledOutput(root_entity=fork, related_entities=related, excluded_entities=[]),
    )

    assert assembled.root_entity["pulse:isForkOf"] == {"@id": parent_id}
    assert assembled.related_entities[:-1] == related
    parent = assembled.related_entities[-1]
    assert parent["id"] == parent_id
    assert parent["type"] == "schema:SoftwareSourceCode"
    assert parent["schema:name"] == "OpenPBTA-analysis"
    assert parent["pulse:githubRepositoryHandle"] == "AlexsLemonade/OpenPBTA-analysis"
    assert parent["identifiers"]["pulse:githubRepositoryHandle"] == "AlexsLemonade/OpenPBTA-analysis"
    assert parent["_stub"] is True
    assert not parent.get("schema:author")


def test_fork_parent_preserves_existing_repository_and_authorship() -> None:
    parent = {
        "id": "https://github.com/AlexsLemonade/OpenPBTA-analysis",
        "type": "schema:SoftwareSourceCode",
        "schema:author": ["https://github.com/observed-author"],
    }
    fork = {
        "id": "https://github.com/d3b-center/OpenPedCan-analysis",
        "type": "schema:SoftwareSourceCode",
        "pulse:isForkOf": parent["id"],
    }
    assembled, _ = emit_fork_parent_stubs(
        AssembledOutput(root_entity=fork, related_entities=[parent], excluded_entities=[]),
    )

    assert assembled.root_entity == fork
    assert assembled.related_entities == [parent]
