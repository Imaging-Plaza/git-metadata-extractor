"""GitHub organizations matched to a ROR record: the organization itself, or
one of its units.

The 2026-12-17 night run gave EPFL's ROR identity to github.com/epfl-dlab
(its display name "EPFL Data Science & AI Lab (dlab)" contains EPFL's
acronym, and dlab.epfl.ch is under epfl.ch): EPFL owned epfl-dlab/GCD, and
the lab survived only as a stub named "epfl-dlab". The same happened to
EPFL-LCSB, EPFL-ENAC, sdsc-ordes, and "Imaging Plaza" became BT Imaging
(Australia). These tests replay the real org agent and the assembled-output
stages on the GitHub organizations and ROR search results recorded in that
run (`fixtures/github_ror_units.json`); no network.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest

from git_metadata_extractor.agents import OrganizationAgentV2, ProviderSet
from git_metadata_extractor.pipeline.stages.article_validation import validate_articles
from git_metadata_extractor.pipeline.stages.author_validation import (
    validate_author_classes,
)
from git_metadata_extractor.pipeline.stages.canonical_projection import (
    project_canonical,
)
from git_metadata_extractor.pipeline.stages.jsonld_build import build_jsonld_output
from git_metadata_extractor.pipeline.stages.models import AssembledOutput
from git_metadata_extractor.pipeline.stages.output_assembly import assemble_output
from git_metadata_extractor.pipeline.stages.ownership_check import (
    demote_github_props_to_units,
    guarantee_repo_author,
    infer_github_handle_parents,
    infer_org_units,
    infer_owners,
    validate_ownership,
)
from git_metadata_extractor.pipeline.stages.prune_dangling_refs import (
    prune_dangling_refs,
)
from git_metadata_extractor.pipeline.stages.reconciliation import (
    reconcile_assembled_identities,
    reconcile_entities,
)
from git_metadata_extractor.providers.base import GitHubProvider
from git_metadata_extractor.schema import load_jsonld_context
from git_metadata_extractor.validation.schema_validation import StrictSchemaValidator

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "github_ror_units.json").read_text(
        encoding="utf-8"
    ),
)
EPFL = "https://ror.org/02s376052"
SDSC = "https://ror.org/02hdt9m26"
ALICE = "https://github.com/alice"


class _RecordedGitHub(GitHubProvider):
    def get_repository(self, full_name: str) -> dict[str, Any]:
        del full_name
        return {}

    def get_user(self, username: str) -> dict[str, Any]:
        del username
        return {}

    def get_organization(self, org_name: str) -> dict[str, Any]:
        return copy.deepcopy(FIXTURE["github_organizations"].get(org_name) or {})

    def get_contributors(self, full_name: str) -> list[dict[str, Any]]:
        del full_name
        return []

    def get_languages(self, full_name: str) -> dict[str, int]:
        del full_name
        return {}

    def get_profile_readme(self, login: str, *, is_organization: bool = False) -> str:
        del login, is_organization
        return ""


class _RecordedROR:
    def __init__(self) -> None:
        self.queries: list[str] = []
        self.records = {
            record["id"]: record
            for hits in FIXTURE["ror_search"].values()
            for record in hits
        }

    def search_organizations(self, query: str) -> list[dict[str, Any]]:
        self.queries.append(query)
        return copy.deepcopy(FIXTURE["ror_search"].get(query, []))

    def get_organization(self, ror_id: str) -> dict[str, Any]:
        return copy.deepcopy(self.records[ror_id])


def _providers(ror: _RecordedROR | None = None) -> ProviderSet:
    return ProviderSet(
        github=_RecordedGitHub(), ror=ror or _RecordedROR(), infoscience=None
    )


def _org_agent(
    context: dict[str, Any], providers: ProviderSet | None = None
) -> dict[str, Any]:
    return asyncio.run(
        OrganizationAgentV2().run(context, providers or _providers())
    ).data


# --------------------------------------------------------------------------
# org agent
# --------------------------------------------------------------------------


def test_lab_github_organization_keeps_its_identity_and_names_its_parent():
    org = _org_agent(
        {
            "org_name": "epfl-dlab",
            "source_repositories": ["https://github.com/epfl-dlab/GCD"],
        }
    )
    assert org["id"] == "https://github.com/epfl-dlab"
    assert org["schema:name"] == "EPFL Data Science & AI Lab (dlab)"
    assert org["identifiers"]["pulse:ror"] is None
    assert org["pulse:owns"] == ["https://github.com/epfl-dlab/GCD"]
    assert org["_ror_parent_candidate"]["id"] == EPFL
    assert org["_ror_parent_candidate"]["acronyms"] == ["EPFL"]
    assert org["_github_ror_relation"]["relation"] == "unit"
    assert "pulse:OrganizationType" not in org  # EPFL's type is not the lab's


def test_organization_own_github_account_takes_the_ror_identity():
    org = _org_agent({"org_name": "SwissDataScienceCenter"})
    assert org["id"] == SDSC
    assert (
        org["pulse:githubOrganizationHandle"]
        == "https://github.com/SwissDataScienceCenter"
    )
    assert org["_github_ror_relation"]["relation"] == "same"
    assert org["_ror_match"]["id"] == SDSC
    assert "_ror_parent_candidate" not in org


def test_namesake_ror_record_is_dropped():
    org = _org_agent({"org_name": "Imaging-Plaza"})
    assert org["id"] == "https://github.com/Imaging-Plaza"
    assert org["identifiers"]["pulse:ror"] is None
    assert "_ror_parent_candidate" not in org
    assert org["_github_ror_relation"]["relation"] == "unrelated"


def test_employer_named_in_a_profile_does_not_own_the_repository():
    # "EPFL" in a contributor's company field: resolved to EPFL, given the
    # extracted repository as context, and not its owner.
    org = _org_agent(
        {
            "org_name": "EPFL",
            "github_lookup_enabled": False,
            "source_repositories": ["https://github.com/epfl-dlab/GCD"],
        }
    )
    assert org["id"] == EPFL
    assert org["pulse:owns"] == []


# --------------------------------------------------------------------------
# the eight repositories, through the assembled-output stages
# --------------------------------------------------------------------------

# owner login, repository, employer named by a contributor (no GitHub account)
REPOSITORIES = {
    "epfl-dlab/GCD": ("epfl-dlab", "EPFL"),
    "EPFL-LCSB/redgem": ("EPFL-LCSB", None),
    "SwissDataScienceCenter/renku-gateway": ("SwissDataScienceCenter", None),
    "lab-cosmo/upet": ("lab-cosmo", None),
    "EPFL-ENAC/CCFatiguePlatform": ("EPFL-ENAC", None),
    "sdsc-ordes/gimie": ("sdsc-ordes", "Swiss Data Science Center"),
    "BIOP/abba_python": ("BIOP", None),
    "Imaging-Plaza/ai-agent": ("Imaging-Plaza", None),
}

# expected owner id, owner name, owner's parent
# Owner ids are GitHub account IRIs: lowercase whatever the login's spelling
# (logins are case-insensitive; `canonicalization.github.github_account_iri`).
EXPECTED = {
    "epfl-dlab/GCD": (
        "https://github.com/epfl-dlab",
        "EPFL Data Science & AI Lab (dlab)",
        EPFL,
    ),
    "EPFL-LCSB/redgem": ("https://github.com/epfl-lcsb", "LCSB@EPFL", EPFL),
    "SwissDataScienceCenter/renku-gateway": (SDSC, "Swiss Data Science Center", None),
    "lab-cosmo/upet": (
        "https://github.com/lab-cosmo",
        "Laboratory of Computational Science and Modeling",
        EPFL,
    ),
    "EPFL-ENAC/CCFatiguePlatform": ("https://github.com/epfl-enac", "EPFL ENAC", EPFL),
    "sdsc-ordes/gimie": (
        "https://github.com/sdsc-ordes",
        "Swiss Data Science Center - ORD",
        SDSC,
    ),
    "BIOP/abba_python": (
        "https://github.com/biop",
        "BioImaging And Optics Platform (BIOP)",
        EPFL,
    ),
    "Imaging-Plaza/ai-agent": (
        "https://github.com/imaging-plaza",
        "Imaging Plaza",
        None,
    ),
}

_REFERENCE_KEYS = (
    "org:unitOf",
    "org:hasUnit",
    "pulse:owns",
    "pulse:ownedBy",
    "org:organization",
    "org:hasMembership",
    "pulse:organizationProfileOf",
    "pulse:hasOrganizationProfile",
)


def _canonical_graph(
    organizations: list[dict[str, Any]], repo_id: str, ror: _RecordedROR
):
    """reconcile → strict validation → assembly → the assembled-output stages
    up to demotion → identity reconciliation → JSON-LD → canonical projection.
    Skips the LLM and the provider-backed stages other than the ROR search."""
    member_of = organizations[0]["id"]
    membership = f"{ALICE}__{member_of}"
    entities = {
        "persons": [
            {
                "id": ALICE,
                "type": "schema:Person",
                "shacl": "pulse:PersonShape",
                "schema:name": "Alice",
                "pulse:githubUsername": ALICE,
                "identifiers": {
                    "pulse:githubUsername": "alice",
                    "uuid": "11111111-1111-4111-8111-111111111111",
                },
                "idSource": "pulse:githubUsername",
                "org:hasMembership": [membership],
            }
        ],
        "organizations": organizations,
        "repositories": [
            {
                "id": repo_id,
                "type": "schema:SoftwareSourceCode",
                "shacl": "pulse:RepositoryShape",
                "schema:name": repo_id.rsplit("/", 1)[1],
                "pulse:githubRepositoryHandle": repo_id,
                "identifiers": {
                    "pulse:githubRepositoryHandle": repo_id,
                    "uuid": "22222222-2222-4222-8222-222222222222",
                },
                "idSource": "pulse:githubRepositoryHandle",
                "schema:author": [ALICE],
            }
        ],
        "memberships": [
            {
                "id": membership,
                "type": "org:Membership",
                "_person_ref": ALICE,
                "org:organization": member_of,
                "org:role": "Member",
                "identifiers": {
                    "uuid": "33333333-3333-4333-8333-333333333333",
                    "pulse:composite": membership,
                },
            }
        ],
        "articles": [],
        "contributions": [],
    }
    reconciled = reconcile_entities(entities)
    reconciled, _ = guarantee_repo_author(reconciled)
    strict = StrictSchemaValidator().validate_batch(
        [("person", e) for e in reconciled.entities["persons"]]
        + [("organization", e) for e in reconciled.entities["organizations"]]
        + [("repository", e) for e in reconciled.entities["repositories"]],
    )
    assembled = assemble_output(reconciled, strict, root_entity_type="repository")
    assembled, _ = validate_articles(assembled, veracity_records=[])
    for stage in (
        validate_author_classes,
        validate_ownership,
        infer_owners,
        validate_ownership,
        prune_dangling_refs,
    ):
        assembled, _ = stage(assembled)
    assembled, _ = asyncio.run(
        infer_github_handle_parents(
            assembled,
            providers=ProviderSet(github=_RecordedGitHub(), ror=ror),
        )
    )
    assembled, _ = infer_org_units(assembled)
    assembled, warnings = demote_github_props_to_units(assembled)
    reconcile_assembled_identities(assembled)
    document = build_jsonld_output(
        assembled=assembled, jsonld_context=load_jsonld_context()
    )
    return project_canonical(document["@graph"])["@graph"], warnings


def _refs(node: dict[str, Any], key: str) -> list[str]:
    value = node.get(key)
    values = value if isinstance(value, list) else [value] if value else []
    return [v["@id"] if isinstance(v, dict) else v for v in values]


def _assert_no_dangling_references(graph: list[dict[str, Any]]) -> None:
    ids = {node["@id"] for node in graph}
    for node in graph:
        for key in _REFERENCE_KEYS:
            for ref in _refs(node, key):
                assert ref in ids, f"{node['@id']} {key} → {ref} is not in the graph"


@pytest.mark.parametrize("full_name", list(REPOSITORIES))
def test_repository_owner_units_and_names(full_name):
    login, employer = REPOSITORIES[full_name]
    repo_id = f"https://github.com/{full_name}"
    ror = _RecordedROR()
    providers = _providers(ror)
    organizations = [
        _org_agent({"org_name": login, "source_repositories": [repo_id]}, providers)
    ]
    if employer:
        organizations.append(
            _org_agent(
                {
                    "org_name": employer,
                    "github_lookup_enabled": False,
                    "source_repositories": [repo_id],
                },
                providers,
            )
        )

    graph, _ = _canonical_graph(organizations, repo_id, ror)
    nodes = {node["@id"]: node for node in graph}
    owner_id, owner_name, parent_id = EXPECTED[full_name]

    repo = nodes[repo_id]
    assert _refs(repo, "pulse:ownedBy") == [owner_id]
    owner = nodes[owner_id]
    assert owner["schema:name"] == owner_name
    assert _refs(owner, "pulse:owns") == [repo_id]
    assert _refs(owner, "org:unitOf") == ([parent_id] if parent_id else [])
    if parent_id:
        parent = nodes[parent_id]
        assert owner_id in _refs(parent, "org:hasUnit")
        assert not _refs(parent, "pulse:owns")  # the parent owns nothing on GitHub
    # One GitHub profile, on the owner, whatever the owner's identity.
    profiles = [node for node in graph if node["@type"] == "pulse:OrganizationProfile"]
    assert [_refs(p, "pulse:organizationProfileOf") for p in profiles] == [[owner_id]]
    assert profiles[0]["pulse:organizationHandle"] == login
    # The membership to the owner stays with it.
    membership = next(node for node in graph if node["@type"] == "org:Membership")
    assert _refs(membership, "org:organization") == [owner_id]
    _assert_no_dangling_references(graph)


def test_ror_identity_on_a_lab_account_is_split_into_a_named_unit():
    """The safety net: an organization that reaches the assembled output with
    EPFL's ROR *and* epfl-dlab's handle (an upstream ROR hint) is split. The
    lab becomes a unit named with its GitHub display name that owns GCD;
    EPFL keeps its identity, name and the membership made to it."""
    repo_id = "https://github.com/epfl-dlab/GCD"
    ror = _RecordedROR()
    organization = _org_agent(
        {"org_name": "epfl-dlab", "ror_id": EPFL, "source_repositories": [repo_id]},
        _providers(ror),
    )
    assert organization["id"] == EPFL
    assert (
        organization["pulse:githubOrganizationHandle"] == "https://github.com/epfl-dlab"
    )

    graph, warnings = _canonical_graph([organization], repo_id, ror)
    nodes = {node["@id"]: node for node in graph}
    lab = nodes["https://github.com/epfl-dlab"]
    assert lab["schema:name"] == "EPFL Data Science & AI Lab (dlab)"
    assert _refs(lab, "org:unitOf") == [EPFL]
    assert _refs(lab, "pulse:owns") == [repo_id]
    assert _refs(nodes[repo_id], "pulse:ownedBy") == ["https://github.com/epfl-dlab"]
    epfl = nodes[EPFL]
    assert epfl["schema:name"] == "École Polytechnique Fédérale de Lausanne"
    assert not _refs(epfl, "pulse:owns")
    assert not _refs(epfl, "pulse:hasOrganizationProfile")
    membership = next(node for node in graph if node["@type"] == "org:Membership")
    assert _refs(membership, "org:organization") == [EPFL]
    assert any("is a unit of" in warning for warning in warnings)
    _assert_no_dangling_references(graph)


# --------------------------------------------------------------------------
# stage units
# --------------------------------------------------------------------------


def _github_org(handle: str, name: str | None = None, **extra: Any) -> dict[str, Any]:
    iri = f"https://github.com/{handle}"
    return {
        "id": iri,
        "type": "org:Organization",
        "shacl": "pulse:OrganizationShape",
        "identifiers": {
            "pulse:githubOrganizationHandle": iri,
            "uuid": f"uuid-{handle}",
        },
        "idSource": "pulse:githubOrganizationHandle",
        "schema:name": name or handle,
        "pulse:githubOrganizationHandle": iri,
        "org:unitOf": [],
        "org:hasUnit": [],
        "pulse:owns": [],
        **extra,
    }


def _ror_org(ror_id: str, name: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": ror_id,
        "type": "org:Organization",
        "shacl": "pulse:OrganizationShape",
        "identifiers": {"pulse:ror": ror_id, "uuid": f"uuid-{ror_id[-9:]}"},
        "idSource": "pulse:ror",
        "schema:name": name,
        "pulse:ror": ror_id,
        "schema:identifier": ror_id,
        "pulse:githubOrganizationHandle": None,
        "org:unitOf": [],
        "org:hasUnit": [],
        "pulse:owns": [],
        **extra,
    }


def _repo(full_name: str, owner: str) -> dict[str, Any]:
    repo_id = f"https://github.com/{full_name}"
    return {
        "id": repo_id,
        "type": "schema:SoftwareSourceCode",
        "schema:name": full_name,
        "pulse:githubRepositoryHandle": repo_id,
        "pulse:ownedBy": {"@id": owner},
    }


def _membership(person: str, org: str) -> dict[str, Any]:
    return {
        "id": f"{person}__{org}",
        "type": "org:Membership",
        "org:organization": org,
        "_person_ref": person,
        "org:role": "Member",
    }


def _person(person: str, *memberships: str) -> dict[str, Any]:
    return {
        "id": person,
        "type": "schema:Person",
        "schema:name": person.rsplit("/", 1)[1],
        "org:hasMembership": list(memberships),
    }


def _by_id(assembled: AssembledOutput) -> dict[str, dict[str, Any]]:
    entities = [assembled.root_entity, *assembled.related_entities]
    return {e["id"]: e for e in entities if isinstance(e, dict)}


def test_parent_candidate_is_attached_without_a_ror_provider():
    sdsc_record = next(
        r for r in FIXTURE["ror_search"]["Swiss Data Science Center"] if r["id"] == SDSC
    )
    lab = _github_org(
        "sdsc-ordes",
        "Swiss Data Science Center - ORD",
        _ror_parent_candidate=sdsc_record,
        **{"pulse:owns": ["https://github.com/sdsc-ordes/gimie"]},
    )
    repo = _repo("sdsc-ordes/gimie", lab["id"])
    assembled = AssembledOutput(root_entity=repo, related_entities=[lab])

    updated, warnings = asyncio.run(
        infer_github_handle_parents(assembled, providers=None)
    )
    nodes = _by_id(updated)
    assert nodes[lab["id"]]["org:unitOf"] == [SDSC]
    assert nodes[lab["id"]]["pulse:owns"] == ["https://github.com/sdsc-ordes/gimie"]
    assert "_ror_parent_candidate" not in nodes[lab["id"]]
    assert nodes[SDSC]["schema:name"] == "Swiss Data Science Center"
    assert nodes[SDSC]["org:hasUnit"] == [lab["id"]]
    assert nodes[SDSC]["pulse:owns"] == []
    assert any("Inserted ROR organization" in w for w in warnings)


def test_parent_candidate_reuses_the_ror_organization_in_the_graph():
    epfl = _ror_org(EPFL, "École Polytechnique Fédérale de Lausanne")
    lab = _github_org(
        "EPFL-LCSB",
        "LCSB@EPFL",
        _ror_parent_candidate={
            "id": EPFL,
            "name": "École Polytechnique Fédérale de Lausanne",
        },
    )
    assembled = AssembledOutput(root_entity=None, related_entities=[epfl, lab])
    updated, _ = asyncio.run(infer_github_handle_parents(assembled, providers=None))
    orgs = [e for e in updated.related_entities if e.get("type") == "org:Organization"]
    assert len(orgs) == 2
    assert _by_id(updated)[EPFL]["org:hasUnit"] == [lab["id"]]


def test_parent_candidate_is_not_added_over_a_nearer_parent():
    school = "https://infoscience.epfl.ch/entities/orgunit/enac"
    lab = _github_org(
        "EPFL-ENAC-IT",
        "ENAC-IT",
        _ror_parent_candidate={
            "id": EPFL,
            "name": "École Polytechnique Fédérale de Lausanne",
        },
        **{"org:unitOf": [school]},
    )
    updated, _ = asyncio.run(
        infer_github_handle_parents(
            AssembledOutput(root_entity=None, related_entities=[lab]),
            providers=None,
        )
    )
    nodes = _by_id(updated)
    assert EPFL not in nodes  # no orphan parent
    assert nodes[lab["id"]]["org:unitOf"] == [school]


def test_organization_own_github_account_found_by_search_is_merged_not_made_a_unit():
    """A GitHub-only SwissDataScienceCenter whose ROR search finds SDSC: it
    *is* SDSC. Memberships, owners and units follow to the ROR id."""
    account = _github_org(
        "swissdatasciencecenter",
        "Swiss Data Science Center",
        **{
            "pulse:owns": ["https://github.com/SwissDataScienceCenter/renku"],
            "pulse:githubOrgFollowers": 140,
            "_github_name": "Swiss Data Science Center",
            "_blog": "https://www.datascience.ch/",
        },
    )
    sdsc = _ror_org(
        SDSC,
        "Swiss Data Science Center",
        **{"pulse:OrganizationType": "pulse:University"},
    )
    unit = _github_org(
        "sdsc-ordes",
        "Swiss Data Science Center - ORD",
        **{"org:unitOf": [account["id"]]},
    )
    account["org:hasUnit"] = [unit["id"]]
    repo = _repo("SwissDataScienceCenter/renku", account["id"])
    bob = "https://github.com/bob"
    memberships = [
        _membership(ALICE, account["id"]),
        _membership(bob, account["id"]),
        _membership(bob, SDSC),
    ]
    assembled = AssembledOutput(
        root_entity=repo,
        related_entities=[
            account,
            sdsc,
            unit,
            _person(ALICE, memberships[0]["id"]),
            _person(bob, memberships[1]["id"], memberships[2]["id"]),
            *memberships,
        ],
    )

    class _SdscOnly:
        def search_organizations(self, query: str) -> list[dict[str, Any]]:
            return copy.deepcopy(FIXTURE["ror_search"]["Swiss Data Science Center"][:1])

    updated, warnings = asyncio.run(
        infer_github_handle_parents(
            assembled,
            providers=ProviderSet(github=_RecordedGitHub(), ror=_SdscOnly()),
        )
    )
    nodes = _by_id(updated)
    assert account["id"] not in nodes
    merged = nodes[SDSC]
    assert merged["schema:name"] == "Swiss Data Science Center"
    assert merged["pulse:OrganizationType"] == "pulse:University"
    assert merged["pulse:githubOrganizationHandle"] == account["id"]
    assert merged["pulse:owns"] == ["https://github.com/SwissDataScienceCenter/renku"]
    assert merged["org:hasUnit"] == [unit["id"]]
    assert merged["org:unitOf"] == []
    assert merged["_github_ror_relation"]["relation"] == "same"
    assert nodes[unit["id"]]["org:unitOf"] == [SDSC]
    assert updated.root_entity["pulse:ownedBy"] == {"@id": SDSC}
    # Memberships follow; bob's two records to SDSC stay two records.
    member_orgs = [
        m["org:organization"] for m in nodes.values() if m["type"] == "org:Membership"
    ]
    assert member_orgs == [SDSC, SDSC, SDSC]
    for person in (ALICE, bob):
        for ref in nodes[person]["org:hasMembership"]:
            assert nodes[ref]["org:organization"] == SDSC
    assert any("merged it into the ROR organization" in w for w in warnings)
    _, pruned = prune_dangling_refs(updated)
    assert not [w for w in pruned if "dropped" in w and "summary" not in w]


def test_org_unit_inference_merges_an_account_named_like_the_only_ror_organization():
    account = _github_org("epfl", "EPFL")
    epfl = _ror_org(EPFL, "EPFL", _acronyms=["EPFL"])
    membership = _membership(ALICE, account["id"])
    assembled = AssembledOutput(
        root_entity=None,
        related_entities=[
            account,
            epfl,
            _person(ALICE, membership["id"]),
            membership,
        ],
    )
    updated, _ = infer_org_units(assembled)
    nodes = _by_id(updated)
    assert account["id"] not in nodes
    assert nodes[EPFL]["pulse:githubOrganizationHandle"] == account["id"]
    assert nodes[EPFL]["org:hasUnit"] == []
    assert nodes[f"{ALICE}__{EPFL}"]["org:organization"] == EPFL
    assert nodes[ALICE]["org:hasMembership"] == [f"{ALICE}__{EPFL}"]


def test_org_unit_inference_still_links_a_lab():
    lab = _github_org("EPFL-Open-Science", "EPFL Open Science")
    epfl = _ror_org(EPFL, "EPFL", _acronyms=["EPFL"])
    updated, _ = infer_org_units(
        AssembledOutput(root_entity=None, related_entities=[lab, epfl])
    )
    nodes = _by_id(updated)
    assert nodes[lab["id"]]["org:unitOf"] == [EPFL]
    assert nodes[EPFL]["org:hasUnit"] == [lab["id"]]


def test_demote_keeps_the_github_account_of_the_organization_itself():
    sdsc = _ror_org(
        SDSC,
        "Swiss Data Science Center",
        **{
            "pulse:githubOrganizationHandle": "https://github.com/SwissDataScienceCenter",
            "pulse:githubOrgFollowers": 140,
            "_github_name": "Swiss Data Science Center",
            "_ror_match": {
                "id": SDSC,
                "name": "Swiss Data Science Center",
                "acronyms": ["SDSC"],
            },
        },
    )
    updated, warnings = demote_github_props_to_units(
        AssembledOutput(root_entity=sdsc, related_entities=[]),
    )
    root = updated.root_entity
    assert updated.related_entities == []
    assert (
        root["pulse:githubOrganizationHandle"]
        == "https://github.com/SwissDataScienceCenter"
    )
    assert root["_followers_count"] == 140  # for the raw GitHub profile
    assert any("kept the handle as its GitHub profile" in w for w in warnings)


def test_demote_merges_a_unit_made_for_the_organization_own_account():
    sdsc = _ror_org(
        SDSC,
        "Swiss Data Science Center",
        **{
            "pulse:githubOrganizationHandle": "https://github.com/SwissDataScienceCenter",
            "_github_ror_relation": {
                "handle": "swissdatasciencecenter",
                "ror": SDSC,
                "relation": "same",
                "reason": "recorded",
            },
        },
    )
    twin = _github_org(
        "SwissDataScienceCenter",
        "SwissDataScienceCenter",
        **{
            "org:unitOf": [SDSC],
            "pulse:owns": ["https://github.com/SwissDataScienceCenter/renku"],
        },
    )
    sdsc["org:hasUnit"] = [twin["id"]]
    membership = _membership(ALICE, twin["id"])
    updated, _ = demote_github_props_to_units(
        AssembledOutput(
            root_entity=sdsc,
            related_entities=[twin, _person(ALICE, membership["id"]), membership],
        )
    )
    nodes = _by_id(updated)
    assert twin["id"] not in nodes
    assert nodes[SDSC]["org:hasUnit"] == []
    assert nodes[SDSC]["pulse:owns"] == [
        "https://github.com/SwissDataScienceCenter/renku"
    ]
    assert nodes[f"{ALICE}__{SDSC}"]["org:organization"] == SDSC


def test_demote_names_the_unit_and_moves_what_it_owns_on_github():
    epfl = _ror_org(
        EPFL,
        "École Polytechnique Fédérale de Lausanne",
        **{
            "pulse:githubOrganizationHandle": "https://github.com/epfl-dlab",
            "pulse:githubOrgFollowers": 122,
            "pulse:OrganizationType": "pulse:University",
            "pulse:owns": [
                "https://github.com/epfl-dlab/GCD",
                "https://github.com/epfl/other",
            ],
            "_github_name": "EPFL Data Science & AI Lab (dlab)",
            "_blog": "dlab.epfl.ch",
            "_ror_match": {
                "id": EPFL,
                "name": "École Polytechnique Fédérale de Lausanne",
                "acronyms": ["EPFL"],
                "links": ["https://www.epfl.ch/"],
            },
        },
    )
    gcd = _repo("epfl-dlab/GCD", EPFL)
    other = _repo("epfl/other", EPFL)
    membership = _membership(ALICE, EPFL)
    updated, warnings = demote_github_props_to_units(
        AssembledOutput(
            root_entity=gcd,
            related_entities=[
                epfl,
                other,
                _person(ALICE, membership["id"]),
                membership,
            ],
        )
    )
    nodes = _by_id(updated)
    lab = nodes["https://github.com/epfl-dlab"]
    assert lab["schema:name"] == "EPFL Data Science & AI Lab (dlab)"
    assert lab["org:unitOf"] == [EPFL]
    assert lab["pulse:owns"] == ["https://github.com/epfl-dlab/GCD"]
    assert lab["pulse:githubOrgFollowers"] == 122
    assert lab["_blog"] == "dlab.epfl.ch"
    assert "pulse:OrganizationType" not in lab  # EPFL's type is not the lab's
    parent = nodes[EPFL]
    assert parent["pulse:owns"] == ["https://github.com/epfl/other"]
    assert parent["pulse:githubOrganizationHandle"] is None
    assert parent["pulse:OrganizationType"] == "pulse:University"
    assert "_blog" not in parent and "_github_name" not in parent
    assert parent["org:hasUnit"] == [lab["id"]]
    assert updated.root_entity["pulse:ownedBy"] == {"@id": lab["id"]}
    assert nodes[other["id"]]["pulse:ownedBy"] == {"@id": EPFL}
    assert nodes[membership["id"]]["org:organization"] == EPFL
    assert any("is a unit of" in w and "GCD" in w for w in warnings)
