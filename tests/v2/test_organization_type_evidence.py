"""Organization type: from registry evidence only, and carried into v3.

Over 100 repositories (2026-12-02) no output carried `pulse:organizationType`.
The v2 graph holds `pulse:OrganizationType` (capital O) and both projections
copied the v3 name, which never occurs there. Organizations built from a ROR
record also went without a type, while an organization with no registry record
was declared `pulse:OtherOrganizationType`: "none of the listed kinds", for a
kind nobody had described.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from git_metadata_extractor.agents.rule_based.organization_agent import (
    OrganizationAgentV2,
)
from git_metadata_extractor.dependencies import build_provider_resources
from git_metadata_extractor.mapping import load_policy
from git_metadata_extractor.pipeline.stages.canonical_projection import (
    project_canonical,
)
from git_metadata_extractor.pipeline.stages.ownership_check import (
    _build_minimal_ror_org,
)
from git_metadata_extractor.pipeline.stages.raw_projection import project_raw
from git_metadata_extractor.pipeline.stages.resolve_company_to_ror import (
    _build_org_stub,
)

if TYPE_CHECKING:
    from git_metadata_extractor.agents.models import AgentResult

ROR = "https://ror.org/02s376052"


@pytest.mark.parametrize(
    ("registry_types", "expected"),
    [
        (None, None),
        ([], None),
        (["education", "funder"], "pulse:University"),
        (["Facility"], "pulse:ResearchInstitution"),
        (["funder", "government"], "pulse:GovernmentAgency"),
        (["company"], "pulse:PrivateCompany"),
        (["archive"], "pulse:OtherOrganizationType"),
    ],
)
def test_type_comes_from_the_registry_record(registry_types, expected) -> None:
    policy = load_policy("policies.extraction")
    assert policy.classify_organization(registry_types) == expected


def _organization(**fields) -> dict:
    return {
        "@id": ROR,
        "@type": "org:Organization",
        "schema:name": "EPFL",
        **fields,
    }


def _organizations(graph: dict) -> list[dict]:
    nodes = []
    for node in graph["@graph"]:
        nodes.extend(node.get("@graph", [node]))
    return [n for n in nodes if n.get("@type") == "org:Organization"]


@pytest.mark.parametrize("project", ["canonical", "raw"])
def test_both_layers_carry_the_v3_property(project: str) -> None:
    nodes = [
        _organization(**{"pulse:OrganizationType": "pulse:University"}),
        {**_organization(), "@id": "https://ror.org/05a28rw58"},
        {
            **_organization(**{"pulse:OrganizationType": "pulse:NotAType"}),
            "@id": "https://ror.org/03yrm5c26",
        },
    ]
    if project == "canonical":
        graph = project_canonical(nodes)
    else:
        graph = project_raw(nodes, run_id="organization-type")

    by_id = {node["@id"]: node for node in _organizations(graph)}
    assert by_id[ROR]["pulse:organizationType"] == ["pulse:University"]
    assert "pulse:organizationType" not in by_id["https://ror.org/05a28rw58"]
    assert "pulse:organizationType" not in by_id["https://ror.org/03yrm5c26"]
    assert all("pulse:OrganizationType" not in node for node in by_id.values())


def test_organizations_built_from_ror_hits_carry_their_type() -> None:
    stub = _build_org_stub(
        {"ror_id": ROR, "name": "EPFL (Switzerland)", "types": ["education"]},
        source="test",
    )
    assert stub is not None
    assert stub["pulse:OrganizationType"] == "pulse:University"

    parent = _build_minimal_ror_org(
        {"id": ROR, "name": "EPFL", "types": ["facility"]},
    )
    assert parent is not None
    assert parent["pulse:OrganizationType"] == "pulse:ResearchInstitution"

    untyped = _build_org_stub({"ror_id": ROR, "name": "EPFL"}, source="test")
    assert untyped is not None
    assert untyped["pulse:OrganizationType"] is None


def test_an_organization_without_a_registry_record_has_no_type() -> None:
    async def run() -> AgentResult:
        resources = build_provider_resources(
            SimpleNamespace(),
            use_mock=True,
            include_rag=False,
        )
        try:
            return await OrganizationAgentV2().run(
                {"organization": {"login": "github"}, "org_name": "github"},
                resources.bundle,
            )
        finally:
            await resources.aclose()

    result = asyncio.run(run())
    assert result.stats["derivation"]["ror_types"] == []
    assert "pulse:OrganizationType" not in result.data
    assert not any("OrganizationType" in warning for warning in result.warnings)
