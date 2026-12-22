from __future__ import annotations

import asyncio
from typing import Any, Callable

from jsonschema import validate

from git_metadata_extractor.agents import OrganizationAgentV2, ProviderSet
from git_metadata_extractor.providers.base import GitHubProvider
from git_metadata_extractor.providers.mock_github import MockGitHubProvider
from git_metadata_extractor.providers.mock_infoscience import MockInfoscienceProvider
from git_metadata_extractor.providers.mock_ror import MockRORProvider


class _FailingGitHubProvider(GitHubProvider):
    def get_repository(self, full_name: str) -> dict[str, Any]:
        raise AssertionError(full_name)

    def get_user(self, username: str) -> dict[str, Any]:
        raise AssertionError(username)

    def get_organization(self, org_name: str) -> dict[str, Any]:
        raise AssertionError(org_name)

    def get_contributors(self, full_name: str) -> list[dict[str, Any]]:
        raise AssertionError(full_name)

    def get_languages(self, full_name: str) -> dict[str, int]:
        raise AssertionError(full_name)


class _GitHubOrganizationWithRepositoriesProvider(GitHubProvider):
    def get_repository(self, full_name: str) -> dict[str, Any]:
        del full_name
        return {}

    def get_user(self, username: str) -> dict[str, Any]:
        del username
        return {}

    def get_organization(self, org_name: str) -> dict[str, Any]:
        return {
            "login": org_name,
            "name": "GitHub",
            "followers": 200000,
            "repositories": ["repo-a", "repo-b"],
        }

    def get_contributors(self, full_name: str) -> list[dict[str, Any]]:
        del full_name
        return []

    def get_languages(self, full_name: str) -> dict[str, int]:
        del full_name
        return {}


def test_organization_agent_output_validates_against_agent_schema(
    load_schema: Callable[[str, str], dict[str, Any]],
) -> None:
    agent = OrganizationAgentV2()
    providers = ProviderSet(
        github=MockGitHubProvider(),
        ror=MockRORProvider(),
        infoscience=MockInfoscienceProvider(),
    )

    result = asyncio.run(
        agent.run(
            {
                "org_name": "github",
                "ror_id": "https://ror.org/02s376052",
            },
            providers,
        ),
    )

    schema = load_schema("agent", "organization")
    validate(instance=result.data, schema=schema)

    assert result.data["schema:name"] == "Ecole Polytechnique Federale de Lausanne"
    assert result.data["pulse:OrganizationType"] == "pulse:University"
    assert result.data["idSource"] == "pulse:ror"
    assert result.data["id"] == "https://ror.org/02s376052"
    assert "schema:alternateName" not in result.data
    assert "source_repositories" not in result.data

    derivation = result.stats.get("derivation")
    assert isinstance(derivation, dict)
    assert derivation["organization_id"] == "https://ror.org/02s376052"
    assert derivation["organization_name"] == "Ecole Polytechnique Federale de Lausanne"
    assert isinstance(derivation["owned_repositories"], list)


def test_organization_agent_falls_back_when_ror_is_unavailable() -> None:
    agent = OrganizationAgentV2()
    providers = ProviderSet(
        github=MockGitHubProvider(),
        ror=MockRORProvider(),
        infoscience=MockInfoscienceProvider(),
    )

    result = asyncio.run(
        agent.run({"org_name": "github", "ror_id": "https://ror.org/000000000"}, providers),
    )

    assert result.warnings
    assert result.data["idSource"] == "pulse:githubOrganizationHandle"
    assert result.data["id"] == "https://github.com/github"


def test_organization_agent_populates_unit_relationships_from_ror_hierarchy() -> None:
    agent = OrganizationAgentV2()
    providers = ProviderSet(
        github=MockGitHubProvider(),
        ror=MockRORProvider(),
        infoscience=MockInfoscienceProvider(),
    )

    result = asyncio.run(
        agent.run({"org_name": "github", "ror_id": "https://ror.org/02s376052"}, providers),
    )

    assert result.data["org:hasUnit"]


def test_organization_agent_permissive_validation_warns_on_malformed_optional_fields() -> None:
    agent = OrganizationAgentV2()
    providers = ProviderSet(
        github=MockGitHubProvider(),
        ror=MockRORProvider(),
        infoscience=MockInfoscienceProvider(),
    )

    result = asyncio.run(
        agent.run(
            {
                "org_name": "github",
                "agent_overrides": {"pulse:OrganizationType": "invalid-type"},
            },
            providers,
        ),
    )

    assert result.warnings
    assert "pulse:OrganizationType" not in result.data
    assert result.raw_output["pulse:OrganizationType"] == "invalid-type"


def test_organization_agent_skips_github_lookup_when_disabled() -> None:
    agent = OrganizationAgentV2()
    providers = ProviderSet(
        github=_FailingGitHubProvider(),
        ror=MockRORProvider(),
        infoscience=MockInfoscienceProvider(),
    )

    result = asyncio.run(
        agent.run(
            {
                "org_name": "EPFL",
                "github_lookup_enabled": False,
                "ror_id": "https://ror.org/02s376052",
            },
            providers,
        ),
    )

    assert result.data["idSource"] == "pulse:ror"
    assert result.data["id"] == "https://ror.org/02s376052"
    assert result.data["identifiers"].get("pulse:githubOrganizationHandle") is None


def test_organization_agent_repository_mode_owns_only_source_repo() -> None:
    agent = OrganizationAgentV2()
    providers = ProviderSet(
        github=_GitHubOrganizationWithRepositoriesProvider(),
        ror=MockRORProvider(),
        infoscience=MockInfoscienceProvider(),
    )

    result = asyncio.run(
        agent.run(
            {
                "org_name": "github",
                "source_repositories": ["owner-org/source-repo"],
            },
            providers,
        ),
    )

    assert result.data["pulse:owns"] == ["owner-org/source-repo"]


def test_organization_agent_surfaces_github_trust_and_activity_signals() -> None:
    """The org agent should pass through `is_verified` (GitHub's
    domain-ownership verification flag), `archived_at`, `public_gists`,
    `following`, and the two `_projects` booleans into the internal
    `_`-prefixed fields. The fixture sets `is_verified=true` so the
    downstream `org_resolver` can short-circuit on a verified org."""
    agent = OrganizationAgentV2()
    providers = ProviderSet(
        github=MockGitHubProvider(),
        ror=MockRORProvider(),
        infoscience=MockInfoscienceProvider(),
    )

    result = asyncio.run(
        agent.run({"org_name": "github"}, providers),
    )

    raw = result.raw_output
    assert raw["_is_verified"] is True
    assert raw["_archived_at"] is None
    assert raw["_public_gists"] == 12
    assert raw["_following_count"] == 0
    assert raw["_has_organization_projects"] is True
    assert raw["_has_repository_projects"] is True


class _OrgUnits(MockInfoscienceProvider):
    """Infoscience returning units that merely contain the word searched for."""

    def __init__(self, *names: str) -> None:
        super().__init__()
        self._names = names

    def search_orgunit(self, query: str) -> list[dict[str, Any]]:
        del query
        return [
            {"name": name, "infoscienceOrgUnitIdentifier": f"0000000{i}-aaaa-4bbb-8ccc-dddddddddddd"}
            for i, name in enumerate(self._names)
        ]


class _SharedAcronymRor(MockRORProvider):
    def search_organizations(self, query: str) -> list[dict[str, Any]]:
        del query
        return [
            {
                "id": "https://ror.org/04mg3nk07",
                "name": "San Diego Supercomputer Center",
                "acronyms": ["SDSC"],
                "country": {"country_code": "US"},
            },
            {
                "id": "https://ror.org/02hdt9m26",
                "name": "Swiss Data Science Center",
                "acronyms": ["SDSC"],
                "country": {"country_code": "CH"},
            },
        ]


def _run_org(name: str, infoscience: Any, ror: Any = None) -> Any:
    providers = ProviderSet(github=MockGitHubProvider(), infoscience=infoscience, ror=ror)
    return asyncio.run(
        OrganizationAgentV2().run(
            {"org_name": name, "github_lookup_enabled": False}, providers,
        ),
    )


def test_one_shared_word_does_not_turn_epfl_into_one_of_its_units() -> None:
    result = _run_org("EPFL", _OrgUnits("Swiss Finance Institute @ EPFL", "EPFL Library"))
    assert result.data["pulse:infoscienceOrganizationIdentifier"] is None
    assert result.data["schema:name"] == "EPFL"
    assert result.data["idSource"] == "uuid"


def test_infoscience_unit_is_still_found_by_its_own_name() -> None:
    units = _OrgUnits("EPFL Library", "Swiss Finance Institute @ EPFL")
    result = _run_org("Swiss Finance Institute @ EPFL", units)
    assert result.data["schema:name"] == "Swiss Finance Institute @ EPFL"
    assert result.data["idSource"] == "pulse:infoscienceOrganizationIdentifier"


def test_a_shared_word_still_prefers_the_swiss_ror_record() -> None:
    result = _run_org("SDSC", _OrgUnits("SDSC Renku Team"), _SharedAcronymRor())
    assert result.data["id"] == "https://ror.org/02hdt9m26"
    assert result.data["pulse:infoscienceOrganizationIdentifier"] is None


def test_an_infoscience_unit_carries_its_own_name() -> None:
    units = _OrgUnits("Swiss Finance Institute @ EPFL")
    result = _run_org("Swiss Finance Institute @ EPFL", units)
    assert result.data["_infoscience_name"] == "Swiss Finance Institute @ EPFL"


class _NationalLibraryRor(MockRORProvider):
    def search_organizations(self, query: str) -> list[dict[str, Any]]:
        del query
        return [
            {
                "id": "https://ror.org/0018qct18",
                "name": "National Library of the Philippines",
                "acronyms": ["NLP"],
                "country": {"country_code": "PH"},
            },
        ]


def test_an_infoscience_affiliation_takes_no_ror_record_abroad() -> None:
    providers = ProviderSet(github=MockGitHubProvider(), infoscience=_OrgUnits(), ror=_NationalLibraryRor())
    result = asyncio.run(
        OrganizationAgentV2().run(
            {"org_name": "NLP", "github_lookup_enabled": False, "epfl_unit": True}, providers,
        ),
    )
    assert "0018qct18" not in repr(result.data)
    assert result.data["_ror_country"] is None
