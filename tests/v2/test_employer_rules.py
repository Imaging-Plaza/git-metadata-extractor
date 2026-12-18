"""Rules that used to lose correct employers after the agents found them.

1. The membership evidence floor dropped self-declared employers (the
   person's own GitHub profile `company`).
2. A handle-list company ("@a, @b, @c") was treated as one organization.
3. Discovery Articles carried a bare DOI and `{"@id"}` author refs and were
   excluded by the strict ArticleShape.
4. OpenAlex co-authors got no employer although their authorship names
   ROR-identified institutions.
5. The LLM bio resolver never ran under the hybrid runtime.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from git_metadata_extractor.canonicalization.membership import membership_iri
from git_metadata_extractor.agents.runtime import AgentRuntime
from git_metadata_extractor.canonicalization.doi import doi_iri, parse_doi
from git_metadata_extractor.canonicalization.github import split_github_handle_list
from git_metadata_extractor.pipeline.stages.models import ReconciledEntities
from git_metadata_extractor.pipeline.stages.output_assembly import assemble_output
from git_metadata_extractor.pipeline.stages.prune_dangling_refs import prune_dangling_refs
from git_metadata_extractor.pipeline.stages.reconciliation import (
    SELF_DECLARED_MEMBERSHIP_SOURCE,
    _normalize_membership_entities,
    normalize_late_articles,
    reconcile_reconciled_identities,
    repoint_memberships,
    reroute_unanchored_unit_memberships,
    self_declared_company,
)
from git_metadata_extractor.validation.schema_validation import StrictSchemaValidator

PERSON = "https://github.com/alice"
ROR = "https://ror.org/02s376052"
ROR_UW = "https://ror.org/01y2jtd41"
UUID_A = "ea4d9658-25e9-4bc4-b10d-783b4a060a93"
UUID_B = "0f8fad5b-d9cb-469f-a165-70867728950e"
UUID_C = "7c9e6679-7425-40de-944b-e07fc1f90ae7"


def _person(company: str | None = None, *, pid: str = PERSON) -> dict[str, Any]:
    person: dict[str, Any] = {
        "id": pid, "type": "schema:Person", "shacl": "pulse:PersonShape",
        "idSource": "pulse:githubUsername", "schema:name": "Alice",
        "pulse:githubUsername": pid,
        "identifiers": {"uuid": UUID_A, "pulse:githubUsername": pid},
    }
    if company is not None:
        person["_company"] = company
    return person


def _placeholder(uuid: str, name: str) -> dict[str, Any]:
    return {
        "id": uuid, "type": "org:Organization", "shacl": "pulse:OrganizationShape",
        "identifiers": {"pulse:ror": None, "uuid": uuid}, "idSource": "uuid",
        "schema:name": name,
    }


def _ror_org(ror: str, name: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": ror, "type": "org:Organization", "shacl": "pulse:OrganizationShape",
        "identifiers": {"pulse:ror": ror, "uuid": UUID_B}, "idSource": "pulse:ror",
        "schema:identifier": ror, "schema:name": name, **extra,
    }


def _membership(person_id: str, org_id: str) -> dict[str, Any]:
    composite = f"{person_id}__{org_id}"
    return {
        "id": composite, "type": "org:Membership", "shacl": "pulse:MembershipShape",
        "identifiers": {"pulse:composite": composite, "uuid": UUID_C},
        "idSource": "pulse:composite", "org:organization": org_id,
        "org:role": None, "time:hasBeginning": None, "time:hasEnd": None,
    }


def _validate_assemble_prune(reconciled: ReconciledEntities):
    payloads = [
        (kind, entity)
        for kind, bucket in (
            ("person", reconciled.entities.get("persons", [])),
            ("organization", reconciled.entities.get("organizations", [])),
            ("article", reconciled.entities.get("articles", [])),
        )
        for entity in bucket
    ] + [("membership", m) for m in reconciled.memberships]
    batch = StrictSchemaValidator().validate_batch(payloads)
    assembled = assemble_output(reconciled, batch, root_entity_type="person")
    return prune_dangling_refs(assembled)


# ---------------------------------------------------------------------------
# 1. Self-declared employers survive the evidence floor
# ---------------------------------------------------------------------------


def _floor(person: dict[str, Any], org: dict[str, Any]):
    persons_by_id = {"P1": person}
    kept, _pairs, warnings = _normalize_membership_entities(
        [{"id": "alice__acme"}],
        person_lookup={"alice": "P1"},
        organization_lookup={"acme": "O1"},
        persons_by_id=persons_by_id,
        organizations_by_id={"O1": org},
    )
    return kept, warnings, persons_by_id["P1"]


@pytest.mark.parametrize(
    ("company", "org"),
    [
        ("Illposed", {"schema:name": "Illposed", "identifiers": {"pulse:ror": None}}),
        # The company string the organization was found under, before a
        # resolver renamed it to the registry name.
        (
            "University of Wisconsin-Madison ",
            {"schema:name": "UW-Madison", "_original_name": "University of Wisconsin-Madison"},
        ),
        ("@pydantic", {"schema:name": "Pydantic", "pulse:githubOrganizationHandle": "https://github.com/pydantic"}),
        ("@ArcaniteSolutions", {"schema:name": "@ArcaniteSolutions", "idSource": "uuid"}),
        ("@TheochemUI, @lab-cosmo, @metatensor", {"schema:name": "@lab-cosmo", "idSource": "uuid"}),
    ],
)
def test_self_declared_membership_is_kept_as_current(company, org):
    kept, warnings, person = _floor(_person(company), org)
    assert len(kept) == 1
    membership = kept[0]
    assert membership["_source"] == SELF_DECLARED_MEMBERSHIP_SOURCE
    evidence = membership["_evidence"][0]
    assert evidence["source"] == SELF_DECLARED_MEMBERSHIP_SOURCE
    assert evidence["retrieval"] == "github.get_user"
    assert evidence["profile"] == PERSON
    assert evidence["text"] == company
    assert evidence["status"] == "current"
    # No role or dates are invented.
    assert not membership.get("org:role")
    assert not membership.get("time:hasBeginning")
    assert not membership.get("time:hasEnd")
    assert any("Kept self-declared Membership" in w for w in warnings)
    assert not person.get("_dropped_affiliations")


@pytest.mark.parametrize("company", [None, "Somewhere Else", "@other-org"])
def test_membership_without_a_statement_is_still_dropped(company):
    """A Membership the person did not declare (model-invented) has no evidence."""
    kept, _warnings, person = _floor(
        _person(company), {"schema:name": "Acme Labs", "idSource": "uuid"},
    )
    assert kept == []
    assert person["_dropped_affiliations"][0]["text"] == "Acme Labs"


def test_self_declared_match_ignores_case_at_sign_and_trailing_punctuation():
    org = {"schema:name": "Swiss Data Science Center", "pulse:githubOrganizationHandle": "https://github.com/SDSC-ORDES"}
    assert self_declared_company(_person("@sdsc-ordes "), org) == "@sdsc-ordes "
    assert self_declared_company(_person("swiss data science center."), org)
    assert self_declared_company(_person("EPFL"), org) is None
    assert self_declared_company({"schema:name": "no company"}, org) is None


# ---------------------------------------------------------------------------
# 2. Handle-list companies name several organizations
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("@TheochemUI, @lab-cosmo, @metatensor", ["@TheochemUI", "@lab-cosmo", "@metatensor"]),
        ("@a @b", ["@a", "@b"]),
        ("@a; @b / @c & @d and @e", ["@a", "@b", "@c", "@d", "@e"]),
        ("@a, @A", None),  # one organization, twice
        ("@sdsc-ordes ", None),  # a single handle is not a list
        ("EPFL - @swisscatplus ", None),  # free text next to a handle
        ("@ AdaptiveMotorControlLab, EPFL", None),
        ("Swiss Data Science Center", None),
        ("", None),
        (None, None),
    ],
)
def test_split_github_handle_list(value, expected):
    assert split_github_handle_list(value) == expected


def test_person_agent_fans_a_handle_list_company_out():
    from git_metadata_extractor.agents import PersonAgentV2, ProviderSet
    from git_metadata_extractor.providers.base import GitHubProvider
    from git_metadata_extractor.providers.mock_infoscience import MockInfoscienceProvider
    from git_metadata_extractor.providers.mock_orcid import MockORCIDProvider

    class _GitHub(GitHubProvider):
        def get_repository(self, full_name: str) -> dict[str, Any]:
            return {}

        def get_user(self, username: str) -> dict[str, Any]:
            return {
                "login": username, "name": "Rohit Goswami",
                "company": "@TheochemUI, @lab-cosmo, @metatensor",
                "html_url": f"https://github.com/{username}",
            }

        def get_organization(self, org_name: str) -> dict[str, Any]:
            return {}

        def get_contributors(self, full_name: str) -> list[dict[str, Any]]:
            return []

        def get_languages(self, full_name: str) -> dict[str, int]:
            return {}

    providers = ProviderSet(
        github=_GitHub(), orcid=MockORCIDProvider(), infoscience=MockInfoscienceProvider(),
    )
    result = asyncio.run(PersonAgentV2().run({"username": "HaoZeke"}, providers))
    memberships = result.data["org:hasMembership"]
    for handle in ("@TheochemUI", "@lab-cosmo", "@metatensor"):
        assert any(ref.endswith(f"_{handle}") for ref in memberships), memberships
    assert not any("," in ref for ref in memberships)


class _StubGitHub:
    def __init__(self, lookups: dict[str, dict[str, Any]]) -> None:
        self._lookups = lookups

    def get_user(self, login: str) -> dict[str, Any]:
        return self._lookups.get(login.lower(), {})


class _NoRor:
    async def search(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return []


def _resolve_company(reconciled: ReconciledEntities, github: Any):
    from git_metadata_extractor.pipeline.stages.resolve_company_to_ror import (
        run_resolve_company_to_ror_stage,
    )

    return asyncio.run(
        run_resolve_company_to_ror_stage(
            reconciled=reconciled, provider=_NoRor(), github_provider=github,
        ),
    )


def test_provider_account_type_marks_an_organization():
    """`GitHubUserMetadata` dumps `account_type`, not the REST `type`."""
    gh = _StubGitHub({"pydantic": {"account_type": "Organization", "name": "Pydantic", "login": "pydantic"}})
    reconciled = ReconciledEntities(entities={"persons": [_person("@pydantic")], "organizations": []})
    _resolve_company(reconciled, gh)
    assert [o["id"] for o in reconciled.entities["organizations"]] == ["https://github.com/pydantic"]
    membership = reconciled.entities["memberships"][0]
    assert membership["org:organization"] == "https://github.com/pydantic"
    assert membership["_evidence"][0]["source"] == SELF_DECLARED_MEMBERSHIP_SOURCE
    assert membership["_evidence"][0]["text"] == "@pydantic"


def test_handle_list_placeholders_fold_into_github_organizations():
    """The agents' "@handle" placeholders become the GitHub organizations,
    their kept Memberships moved along (no duplicates, no dangling refs)."""
    company = "@TheochemUI, @lab-cosmo, @metatensor"
    person = _person(company)
    placeholders = [_placeholder(UUID_A, "@TheochemUI"), _placeholder(UUID_B, "@lab-cosmo")]
    kept = [_membership(PERSON, UUID_A), _membership(PERSON, UUID_B)]
    person["org:hasMembership"] = [m["id"] for m in kept]
    reconciled = ReconciledEntities(
        entities={"persons": [person], "organizations": placeholders}, memberships=kept,
    )
    gh = _StubGitHub({
        handle: {"account_type": "Organization", "name": name, "login": handle}
        for handle, name in (("theochemui", "TheochemUI"), ("lab-cosmo", "COSMO"), ("metatensor", "metatensor"))
    })
    result = _resolve_company(reconciled, gh)

    org_ids = {o["id"] for o in reconciled.entities["organizations"]}
    assert org_ids == {
        "https://github.com/theochemui", "https://github.com/lab-cosmo", "https://github.com/metatensor",
    }
    assert result.placeholders_folded == 2
    reconcile_reconciled_identities(reconciled)
    targets = sorted(m["org:organization"] for m in reconciled.memberships)
    assert targets == sorted(org_ids)
    person = reconciled.entities["persons"][0]
    assert sorted(person["org:hasMembership"]) == sorted(f"{PERSON}__{org}" for org in org_ids)

    output, _warnings = _validate_assemble_prune(reconciled)
    surviving = {e["org:organization"] for e in output.related_entities if e["type"] == "org:Membership"}
    assert surviving == org_ids
    assert not [e for e in output.excluded_entities if e.get("type") == "org:Membership"]


def test_handle_held_by_a_ror_organization_keeps_the_ror_identity():
    """A repository owner already resolved to ROR carries the handle: the
    Membership goes to it, and no second organization is minted."""
    sdsc = _ror_org(ROR, "Swiss Data Science Center", **{"pulse:githubOrganizationHandle": "https://github.com/sdsc-ordes"})
    placeholder = _placeholder(UUID_A, "@sdsc-ordes")
    person = _person("@sdsc-ordes")
    kept = [_membership(PERSON, UUID_A)]
    person["org:hasMembership"] = [kept[0]["id"]]
    reconciled = ReconciledEntities(
        entities={"persons": [person], "organizations": [sdsc, placeholder]}, memberships=kept,
    )
    gh = _StubGitHub({"sdsc-ordes": {"type": "Organization", "name": "SDSC", "login": "sdsc-ordes"}})
    _resolve_company(reconciled, gh)
    assert [o["id"] for o in reconciled.entities["organizations"]] == [ROR]
    assert "@sdsc-ordes" in reconciled.entities["organizations"][0]["_aliases"]
    reconcile_reconciled_identities(reconciled)
    assert [m["id"] for m in reconciled.memberships] == [f"{PERSON}__{ROR}"]
    assert reconciled.entities["persons"][0]["org:hasMembership"] == [f"{PERSON}__{ROR}"]


# ---------------------------------------------------------------------------
# Memberships move with their organization
# ---------------------------------------------------------------------------


def test_repoint_memberships_patches_both_collections_and_merges_duplicates():
    person = _person()
    kept = _membership(PERSON, UUID_A)  # kept by reconciliation
    late = _membership(PERSON, ROR)  # added later by a resolver
    late["org:role"] = "Engineer"
    person["org:hasMembership"] = [kept["id"], late["id"]]
    reconciled = ReconciledEntities(
        entities={"persons": [person], "memberships": [late]}, memberships=[kept],
    )
    moved = repoint_memberships(reconciled, {UUID_A: ROR}, source="test")
    assert moved == 1
    memberships = [*reconciled.memberships, *reconciled.entities["memberships"]]
    assert [m["id"] for m in memberships] == [f"{PERSON}__{ROR}"]
    assert memberships[0]["org:role"] == "Engineer"
    assert reconciled.entities["persons"][0]["org:hasMembership"] == [f"{PERSON}__{ROR}"]


def test_repointing_a_dated_membership_keeps_it_apart_from_an_undated_one():
    # Dates are part of a membership's identity (canonicalization.membership):
    # a dated ORCID position and an undated GitHub affiliation stay two.
    person = _person()
    kept = _membership(PERSON, UUID_A)
    kept["time:hasBeginning"] = "2020-01-01"
    late = _membership(PERSON, ROR)
    late["org:role"] = "Engineer"
    person["org:hasMembership"] = [kept["id"], late["id"]]
    reconciled = ReconciledEntities(
        entities={"persons": [person], "memberships": [late]}, memberships=[kept],
    )
    assert repoint_memberships(reconciled, {UUID_A: ROR}, source="test") == 1
    dated = membership_iri(PERSON, ROR, "2020-01-01")
    memberships = [*reconciled.memberships, *reconciled.entities["memberships"]]
    assert [m["id"] for m in memberships] == [dated, f"{PERSON}__{ROR}"]
    assert memberships[0]["time:hasBeginning"] == "2020-01-01"
    assert memberships[0]["org:organization"] == ROR
    assert reconciled.entities["persons"][0]["org:hasMembership"] == [dated, f"{PERSON}__{ROR}"]


def test_placeholder_resolver_patches_memberships_kept_by_reconciliation():
    from git_metadata_extractor.pipeline.stages.resolve_placeholder_orgs_to_ror import (
        STAGE_SOURCE_TAG,
        run_resolve_placeholder_orgs_to_ror_stage,
    )

    class _Provider:
        async def search(self, *, query: str, **_kwargs: Any) -> list[dict[str, Any]]:
            return [{"score": 0.95, "types": ["education"], "name": "EPFL", "ror_id": ROR}] if query == "EPFL" else []

    person = _person()
    kept = _membership(PERSON, UUID_A)
    person["org:hasMembership"] = [kept["id"]]
    reconciled = ReconciledEntities(
        entities={"persons": [person], "organizations": [_placeholder(UUID_A, "EPFL")]},
        memberships=[kept],
    )
    result = asyncio.run(
        run_resolve_placeholder_orgs_to_ror_stage(reconciled=reconciled, provider=_Provider()),
    )
    assert result.memberships_rewritten == 1
    kept = reconciled.memberships[0]
    person = reconciled.entities["persons"][0]
    assert kept["org:organization"] == ROR
    assert kept["id"] == f"{PERSON}__{ROR}"
    assert kept["_source"] == STAGE_SOURCE_TAG
    assert person["org:hasMembership"] == [f"{PERSON}__{ROR}"]


def test_unidentified_unit_memberships_move_to_its_identified_parent():
    person = _person("Eliceiri/LOCI lab, UW-Madison")
    lab = _placeholder(UUID_A, "Eliceiri/LOCI lab, UW-Madison")
    lab["org:unitOf"] = [ROR_UW]
    uw = _ror_org(ROR_UW, "University of Wisconsin-Madison")
    kept = _membership(PERSON, UUID_A)
    person["org:hasMembership"] = [kept["id"]]
    reconciled = ReconciledEntities(
        entities={"persons": [person], "organizations": [lab, uw]}, memberships=[kept],
    )
    warnings = reroute_unanchored_unit_memberships(reconciled)
    assert len(warnings) == 1
    assert "Rerouted 1 Membership(s)" in warnings[0]
    kept = reconciled.memberships[0]
    person = reconciled.entities["persons"][0]
    assert kept["org:organization"] == ROR_UW
    assert kept["_source"] == "unit_parent_reroute"
    assert person["org:hasMembership"] == [f"{PERSON}__{ROR_UW}"]

    output, _warnings = _validate_assemble_prune(reconciled)
    memberships = [e for e in output.related_entities if e["type"] == "org:Membership"]
    assert [m["org:organization"] for m in memberships] == [ROR_UW]


def test_unit_with_no_or_several_identified_parents_is_left_alone():
    lab = _placeholder(UUID_A, "Some lab")
    lab["org:unitOf"] = [ROR, ROR_UW]
    kept = _membership(PERSON, UUID_A)
    reconciled = ReconciledEntities(
        entities={
            "persons": [_person()],
            "organizations": [lab, _ror_org(ROR, "EPFL"), _ror_org(ROR_UW, "UW")],
        },
        memberships=[kept],
    )
    assert reroute_unanchored_unit_memberships(reconciled) == []
    assert reconciled.memberships[0]["org:organization"] == UUID_A


def test_org_resolver_adds_the_ror_parent_of_an_unidentified_unit():
    from git_metadata_extractor.pipeline.stages.refine_with_llm import (
        ORG_RESOLVER_PARENT_SOURCE,
        _materialize_unit_parent,
    )

    class _Ror:
        def get_organization(self, ror_id: str) -> dict[str, Any]:
            assert ror_id == ROR_UW
            return {"id": ROR_UW, "name": "University of Wisconsin-Madison", "types": ["education"]}

    lab = _placeholder(UUID_A, "Eliceiri/LOCI lab")
    lab["org:unitOf"] = [ROR_UW]
    reconciled = ReconciledEntities(entities={"organizations": [lab]})
    providers = SimpleNamespace(ror=_Ror())
    warning = asyncio.run(_materialize_unit_parent(lab, reconciled=reconciled, providers=providers))
    assert warning and ROR_UW in warning
    parent = reconciled.entities["organizations"][1]
    assert parent["id"] == ROR_UW
    assert parent["schema:name"] == "University of Wisconsin-Madison"
    assert parent["_source"] == ORG_RESOLVER_PARENT_SOURCE
    assert StrictSchemaValidator().validate("organization", parent).is_valid
    # Present now: nothing more to add.
    assert asyncio.run(_materialize_unit_parent(lab, reconciled=reconciled, providers=providers)) is None
    # An identified unit needs no parent to carry its Memberships.
    anchored = _ror_org(ROR, "EPFL", **{"org:unitOf": ["https://ror.org/0aaaaaa00"]})
    assert asyncio.run(_materialize_unit_parent(anchored, reconciled=reconciled, providers=providers)) is None


# ---------------------------------------------------------------------------
# 3. DOIs are canonical wherever Articles are produced
# ---------------------------------------------------------------------------

DOI = "10.1038/s41592-020-01018-x"
DOI_URL = f"https://doi.org/{DOI}"


@pytest.mark.parametrize(
    "value",
    [
        DOI, f"doi:{DOI}", f"DOI: {DOI}", DOI_URL, f"{DOI_URL}/", f"http://doi.org/{DOI}",
        f"https://dx.doi.org/{DOI}", f"http://dx.doi.org/{DOI}", f"doi.org/{DOI}", f"  HTTPS://DOI.ORG/{DOI} ",
    ],
)
def test_doi_forms_normalise_to_the_canonical_url(value):
    from git_metadata_extractor.pipeline.stages.article_validation import _normalize_doi_url
    from git_metadata_extractor.pipeline.stages.refine_with_llm import _extract_bare_doi

    assert doi_iri(value) == DOI_URL
    assert parse_doi(value) == DOI
    assert _extract_bare_doi(value) == DOI
    assert _normalize_doi_url(value) == DOI_URL


@pytest.mark.parametrize("value", ["", "not a doi", "https://example.org/10.1/x", "10.1038"])
def test_article_validation_rejects_non_dois(value):
    from git_metadata_extractor.pipeline.stages.article_validation import _normalize_doi_url

    assert _normalize_doi_url(value) is None


def test_late_articles_get_canonical_doi_and_string_authors():
    article = {
        "id": DOI_URL, "identifiers": {"schema:identifier": DOI}, "schema:identifier": f"doi:{DOI}",
        "schema:author": [{"@id": PERSON}, PERSON, {"@id": "https://orcid.org/0000-0002-1825-0097"}],
    }
    normalize_late_articles([article])
    assert article["identifiers"]["schema:identifier"] == DOI_URL
    assert article["schema:identifier"] == DOI_URL
    assert article["schema:author"] == [PERSON, "https://orcid.org/0000-0002-1825-0097"]


# ---------------------------------------------------------------------------
# 4. OpenAlex co-authors get their ROR-identified institutions
# ---------------------------------------------------------------------------

ORCID = "https://orcid.org/0000-0002-1825-0097"
OPENALEX_WORK = {
    "id": "https://openalex.org/W3108204857",
    "publication_date": "2020-12-14",
    "authorships": [
        {
            "author": {"display_name": "Carsen Stringer", "orcid": ORCID},
            "institutions": [
                {"id": "https://openalex.org/I1", "display_name": "Janelia Research Campus",
                 "ror": "https://ror.org/013sk6x84", "type": "facility"},
                {"id": "https://openalex.org/I2", "display_name": "No ROR Institute", "ror": None},
            ],
        },
        {"author": {"display_name": "No ORCID", "orcid": None}, "institutions": []},
    ],
}


class _Response:
    status_code = 200

    def json(self) -> dict[str, Any]:
        return OPENALEX_WORK


def test_openalex_lookup_keeps_ror_identified_institutions(monkeypatch):
    from git_metadata_extractor.pipeline.stages import refine_with_llm

    monkeypatch.setattr(refine_with_llm.requests, "get", lambda *_a, **_k: _Response())
    work = refine_with_llm._openalex_lookup_doi(DOI)
    assert work["doi"] == DOI_URL
    assert work["id"] == OPENALEX_WORK["id"]
    assert work["authorships"][0]["institutions"] == [{
        "ror": "https://ror.org/013sk6x84", "name": "Janelia Research Campus",
        "type": "facility", "openalex_id": "https://openalex.org/I1",
    }]


def test_openalex_lookup_failure_is_none(monkeypatch):
    from git_metadata_extractor.pipeline.stages import refine_with_llm

    class _NotFound:
        status_code = 404

    monkeypatch.setattr(refine_with_llm.requests, "get", lambda *_a, **_k: _NotFound())
    assert refine_with_llm._openalex_lookup_doi(DOI) is None


def test_discovered_article_and_coauthor_membership_survive_strict_validation(monkeypatch):
    from git_metadata_extractor.agents.llm.refiners.discovery.agent import DiscoveredArticle
    from git_metadata_extractor.pipeline.stages import refine_with_llm

    monkeypatch.setattr(refine_with_llm.requests, "get", lambda *_a, **_k: _Response())
    proposal = DiscoveredArticle(
        **{"schema:name": "Cellpose", "schema:identifier": f"doi:{DOI}"}, confidence=0.9,
    )
    article, new_persons, warning = refine_with_llm._materialize_article(proposal, set(), set(), {})
    assert warning is None
    assert article["schema:identifier"] == DOI_URL
    assert article["identifiers"]["schema:identifier"] == DOI_URL
    assert article["schema:author"] == [ORCID]
    assert [p["id"] for p in new_persons] == [ORCID]
    assert [i["ror"] for i in new_persons[0]["_openalex_affiliations"]] == ["https://ror.org/013sk6x84"]

    reconciled = ReconciledEntities(
        entities={"persons": new_persons, "organizations": [], "articles": [article]},
    )
    person = reconciled.entities["persons"][0]
    org_bucket = reconciled.entities["organizations"]
    warnings = refine_with_llm._add_openalex_memberships(
        person, reconciled=reconciled, org_bucket=org_bucket, existing_org_ids=set(),
    )
    assert len(warnings) == 1
    assert [o["id"] for o in org_bucket] == ["https://ror.org/013sk6x84"]
    membership = reconciled.memberships[0]
    assert membership["id"] == f"{ORCID}__https://ror.org/013sk6x84"
    assert membership["time:hasBeginning"] is None
    evidence = membership["_evidence"][0]
    assert evidence["source"] == refine_with_llm.OPENALEX_MEMBERSHIP_SOURCE
    assert evidence["work"] == DOI_URL
    assert evidence["status"] == "at_publication"
    assert person["org:hasMembership"] == [membership["id"]]
    # Idempotent.
    assert refine_with_llm._add_openalex_memberships(
        person, reconciled=reconciled, org_bucket=org_bucket, existing_org_ids={"https://ror.org/013sk6x84"},
    ) == []
    assert len(reconciled.memberships) == 1

    reconcile_reconciled_identities(reconciled)
    output, _warnings = _validate_assemble_prune(reconciled)
    assert not output.excluded_entities, output.excluded_entities
    types = sorted(e["type"] for e in output.related_entities)
    assert types == ["org:Membership", "org:Organization", "schema:ScholarlyArticle"]


# ---------------------------------------------------------------------------
# 5. The LLM bio resolver is opt-in under hybrid
# ---------------------------------------------------------------------------


def _bio_stage_applies(runtime: AgentRuntime) -> bool:
    from git_metadata_extractor.pipeline.run import RESOLVER_CHAIN

    stage = next(s for s in RESOLVER_CHAIN if s.name == "resolve_bio_to_ror_llm")
    return bool(stage.applies(SimpleNamespace(runtime=runtime)))


@pytest.mark.parametrize(
    ("runtime", "hybrid_flag", "llm_flag", "expected"),
    [
        (AgentRuntime.HYBRID, None, None, False),  # unchanged default
        (AgentRuntime.HYBRID, "false", None, False),
        (AgentRuntime.HYBRID, "true", None, True),
        (AgentRuntime.HYBRID, "1", "false", False),  # the stage's own switch still wins
        (AgentRuntime.LLM, None, None, True),
        (AgentRuntime.LLM, "false", None, True),
        (AgentRuntime.RULE_BASED, "true", None, False),
    ],
)
def test_bio_resolver_llm_gate(monkeypatch, runtime, hybrid_flag, llm_flag, expected):
    for name, value in (
        ("V2_HYBRID_BIO_RESOLVER_ENABLED", hybrid_flag), ("V2_RESOLVE_BIO_TO_ROR_LLM", llm_flag),
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert _bio_stage_applies(runtime) is expected
