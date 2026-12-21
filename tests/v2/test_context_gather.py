from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from git_metadata_extractor.agents import ProviderSet
from git_metadata_extractor.providers.detection.models import GitHubURLClassification, GitHubURLType
from git_metadata_extractor.pipeline.stages import gather_context
from git_metadata_extractor.pipeline.stages.context_gather import RequiredProviderUnavailableError
from git_metadata_extractor.providers.base import (
    GitHubProvider,
    ORCIDProvider,
    ORCIDRecord,
    ORCIDSearchHit,
)

EXPECTED_CONTRIBUTOR_COUNT = 2


class _DummyGitHubProvider(GitHubProvider):
    def get_repository(self, full_name: str) -> dict[str, Any]:
        return {
            "full_name": full_name,
            "readme_content": "# Hello World",
            "description": "Hello world repository",
            "owner": {"login": "octocat", "type": "User"},
        }

    def get_user(self, username: str) -> dict[str, Any]:
        return {
            "login": username,
            "name": "Alice Example",
            "orcid": "0000-0002-1825-0097",
            "repositories": [f"{username}/repo-a", "repo-b"],
        }

    def get_organization(self, org_name: str) -> dict[str, Any]:
        return {
            "login": org_name,
            "name": "Org Example",
            "members": ["alice", "bob"],
            "repositories": [f"{org_name}/repo-a", f"{org_name}/repo-b"],
        }

    def get_contributors(self, full_name: str) -> list[dict[str, Any]]:
        del full_name
        return [{"login": "alice"}, {"login": "bob"}]

    def get_languages(self, full_name: str) -> dict[str, int]:
        del full_name
        return {"Python": 42}


class _DummyORCIDProvider(ORCIDProvider):
    def get_person_by_orcid(self, orcid_id: str) -> ORCIDRecord:
        return ORCIDRecord(
            orcid_id=orcid_id,
            name="Alice Example",
            employment=[],
            education=[],
            affiliations=["EPFL"],
        )

    def search_persons(
        self,
        query: str,
        *,
        rows: int = 50,
        start: int = 0,
    ) -> list[ORCIDSearchHit]:
        del query, rows, start
        return []


def test_repository_context_contains_expected_sections() -> None:
    providers = ProviderSet(github=_DummyGitHubProvider())
    url_info = GitHubURLClassification(
        normalized_url="https://github.com/octocat/Hello-World",
        detected_type=GitHubURLType.REPOSITORY,
        owner="octocat",
        repo="Hello-World",
    )

    bundle = asyncio.run(gather_context("repository", url_info, providers))

    repository_context = bundle.context["repository"]
    assert repository_context["metadata"]["full_name"] == "octocat/Hello-World"
    assert repository_context["readme_content"] == "# Hello World"
    assert len(repository_context["contributors"]) == EXPECTED_CONTRIBUTOR_COUNT
    assert "Python" in repository_context["languages"]


def test_user_context_contains_profile_repos_and_orcid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Per-repo gimie context is opt-in; enable it to exercise the path.
    monkeypatch.setenv("V2_EXPAND_OWNED_REPOS", "true")
    providers = ProviderSet(
        github=_DummyGitHubProvider(),
        orcid=_DummyORCIDProvider(),
    )
    url_info = GitHubURLClassification(
        normalized_url="https://github.com/alice",
        detected_type=GitHubURLType.USER,
        owner="alice",
        repo=None,
    )

    bundle = asyncio.run(gather_context("user", url_info, providers))

    user_context = bundle.context["user"]
    assert user_context["profile"]["login"] == "alice"
    assert user_context["owned_repos"] == ["alice/repo-a", "repo-b"]
    assert set(user_context["repository_contexts"]) == {"alice/repo-a", "alice/repo-b"}
    assert user_context["orcid_data"]["name"] == "Alice Example"


def test_user_context_skips_per_repo_gimie_when_expansion_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Default (V2_EXPAND_OWNED_REPOS unset/false): owned repos are kept
    # as names for `pulse:owns` references, but NO per-repo gimie runs.
    monkeypatch.delenv("V2_EXPAND_OWNED_REPOS", raising=False)

    class _ExplodingOnRepoGitHubProvider(_DummyGitHubProvider):
        def get_repository(self, full_name: str) -> dict[str, Any]:
            raise AssertionError(
                f"get_repository must not run with expansion disabled: {full_name}",
            )

    providers = ProviderSet(
        github=_ExplodingOnRepoGitHubProvider(),
        orcid=_DummyORCIDProvider(),
    )
    url_info = GitHubURLClassification(
        normalized_url="https://github.com/alice",
        detected_type=GitHubURLType.USER,
        owner="alice",
        repo=None,
    )

    bundle = asyncio.run(gather_context("user", url_info, providers))

    user_context = bundle.context["user"]
    assert user_context["owned_repos"] == ["alice/repo-a", "repo-b"]
    assert user_context["repository_contexts"] == {}


def test_org_context_contains_profile_members_and_repositories(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("V2_EXPAND_OWNED_REPOS", "true")
    providers = ProviderSet(github=_DummyGitHubProvider())
    url_info = GitHubURLClassification(
        normalized_url="https://github.com/orgs/example",
        detected_type=GitHubURLType.ORGANIZATION,
        owner="example",
        repo=None,
    )

    bundle = asyncio.run(gather_context("organization", url_info, providers))

    organization_context = bundle.context["organization"]
    assert organization_context["profile"]["login"] == "example"
    assert organization_context["members"] == ["alice", "bob"]
    assert organization_context["owned_repos"] == ["example/repo-a", "example/repo-b"]
    assert set(organization_context["repository_contexts"]) == {
        "example/repo-a",
        "example/repo-b",
    }


def test_optional_repository_context_failures_are_warnings_for_user_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("V2_EXPAND_OWNED_REPOS", "true")

    class _PartiallyFailingGitHubProvider(_DummyGitHubProvider):
        def get_repository(self, full_name: str) -> dict[str, Any]:
            if full_name.endswith("repo-b"):
                raise RuntimeError("repo unavailable")
            return super().get_repository(full_name)

    providers = ProviderSet(
        github=_PartiallyFailingGitHubProvider(),
        orcid=_DummyORCIDProvider(),
    )
    url_info = GitHubURLClassification(
        normalized_url="https://github.com/alice",
        detected_type=GitHubURLType.USER,
        owner="alice",
        repo=None,
    )

    bundle = asyncio.run(gather_context("user", url_info, providers))

    user_context = bundle.context["user"]
    assert set(user_context["repository_contexts"]) == {"alice/repo-a"}
    assert any(
        "Repository metadata lookup failed for alice/repo-b" in warning
        for warning in bundle.warnings
    )


def test_missing_optional_orcid_adds_warning_instead_of_error() -> None:
    class _NoOrcidGitHubProvider(_DummyGitHubProvider):
        def get_user(self, username: str) -> dict[str, Any]:
            payload = super().get_user(username)
            payload.pop("orcid", None)
            return payload

    providers = ProviderSet(github=_NoOrcidGitHubProvider())
    url_info = GitHubURLClassification(
        normalized_url="https://github.com/alice",
        detected_type=GitHubURLType.USER,
        owner="alice",
        repo=None,
    )

    bundle = asyncio.run(gather_context("user", url_info, providers))

    assert any("ORCID data unavailable" in warning for warning in bundle.warnings)


def test_repository_context_round_trips_through_json() -> None:
    # The LLM agents json.dumps slices of this context (sort_keys=True, no
    # default=), so a value JSON cannot encode fails them before any LLM call;
    # /v2/extract also returns the whole context as `gathered_context`.
    providers = ProviderSet(github=_DummyGitHubProvider())
    url_info = GitHubURLClassification(
        normalized_url="https://github.com/octocat/Hello-World",
        detected_type=GitHubURLType.REPOSITORY,
        owner="octocat",
        repo="Hello-World",
    )

    bundle = asyncio.run(gather_context("repository", url_info, providers))

    assert json.loads(json.dumps(bundle.context, sort_keys=True)) == bundle.context


def test_repository_context_raises_when_required_github_call_fails() -> None:
    class _FailingGitHubProvider(_DummyGitHubProvider):
        def get_repository(self, full_name: str) -> dict[str, Any]:
            del full_name
            raise RuntimeError("github unavailable")

    providers = ProviderSet(github=_FailingGitHubProvider())
    url_info = GitHubURLClassification(
        normalized_url="https://github.com/octocat/Hello-World",
        detected_type=GitHubURLType.REPOSITORY,
        owner="octocat",
        repo="Hello-World",
    )

    with pytest.raises(RequiredProviderUnavailableError, match="repository metadata lookup"):
        asyncio.run(gather_context("repository", url_info, providers))


class _ForkGitHubProvider(_DummyGitHubProvider):
    """A fork of `upstream/Hello-World` whose list repeats its parent's people."""

    def get_repository(self, full_name: str) -> dict[str, Any]:
        return {
            **super().get_repository(full_name),
            "fork": True,
            "parent": {"html_url": None, "full_name": "upstream/Hello-World"},
        }

    def get_contributors(self, full_name: str) -> list[dict[str, Any]]:
        if full_name == "upstream/Hello-World":
            return [{"login": "Alice"}, {"login": "bob"}]
        return [{"login": "alice"}, {"login": "bob"}, {"login": "carol"}]


_FORK = GitHubURLClassification(
    normalized_url="https://github.com/octocat/Hello-World",
    detected_type=GitHubURLType.REPOSITORY,
    owner="octocat",
    repo="Hello-World",
)


def test_a_fork_lists_only_the_people_its_parent_does_not() -> None:
    """Decision D2 (2026-12-21): a fork's contributors are its own, not its parent's."""
    providers = ProviderSet(github=_ForkGitHubProvider())

    bundle = asyncio.run(gather_context("repository", _FORK, providers))

    repository = bundle.context["repository"]
    assert [row["login"] for row in repository["contributors"]] == ["carol"]
    coverage = repository["contributor_coverage"]
    assert (coverage["fork_of"], coverage["upstream_excluded"]) == (
        "upstream/Hello-World",
        2,
    )


def test_a_fork_whose_parent_cannot_be_read_lists_nobody() -> None:
    """Without the parent's list the fork's own people cannot be told apart."""

    class _UnreadableParent(_ForkGitHubProvider):
        def get_contributors(self, full_name: str) -> list[dict[str, Any]]:
            if full_name == "upstream/Hello-World":
                message = "github unavailable"
                raise RuntimeError(message)
            return super().get_contributors(full_name)

    bundle = asyncio.run(
        gather_context("repository", _FORK, ProviderSet(github=_UnreadableParent())),
    )

    repository = bundle.context["repository"]
    assert repository["contributors"] == []
    coverage = repository["contributor_coverage"]
    assert (coverage["status"], coverage["reason"]) == (
        "unavailable",
        "fork_parent_contributors_unavailable",
    )
    assert any("fork_parent_contributors_unavailable" in w for w in bundle.warnings)
