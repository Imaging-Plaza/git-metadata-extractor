"""Identity rules: lowercase GitHub account IRIs, standalone `@handle`s, ROR
record names, and evidence that survives both.

Cases come from the i/j runs of 18 Dec 2026: `github.com/BIOP` and
`github.com/biop` as two organizations, the organization "3" read out of
`simple-icons@3.1.0`, and ROR 01zbnvs85 named `Meta` in one repository and
`Meta (United States)` in another.
"""

from __future__ import annotations

import asyncio
from typing import Any

from git_metadata_extractor.canonicalization.github import (
    canonical_account_reference,
    find_at_handles,
    github_account_iri,
    github_org_iri,
    github_repo_iri,
)
from git_metadata_extractor.canonicalization.id_resolution import (
    resolve_organization_id,
    resolve_person_id,
    resolve_repository_id,
)
from git_metadata_extractor.observation.evidence import EvidenceTrace, _id_forms, _safe
from git_metadata_extractor.pipeline.stages.canonical_projection import profile_iri
from git_metadata_extractor.pipeline.stages.identity_rules import (
    canonicalize_github_accounts,
    name_infoscience_units,
    name_ror_organizations,
)
from git_metadata_extractor.pipeline.stages.models import AssembledOutput
from git_metadata_extractor.pipeline.stages.refine_with_llm import (
    _infoscience_unit_name,
)
from git_metadata_extractor.pipeline.stages.resolve_company_to_ror import (
    _extract_at_handles,
)

# --- GitHub account IRIs ------------------------------------------------------


def test_account_iri_is_lowercase_and_values_keep_their_spelling() -> None:
    assert github_account_iri("BIOP") == "https://github.com/biop"
    assert github_account_iri("@AdaptiveMotorControlLab") == "https://github.com/adaptivemotorcontrollab"
    assert github_account_iri("https://github.com/RomainGuiet/") == "https://github.com/romainguiet"
    # The URL helpers build handle values: GitHub's spelling stays.
    assert github_org_iri("BIOP") == "https://github.com/BIOP"
    # Repositories keep their spelling: the crawler, Neo4j and GrimoireLab key them by it.
    assert github_repo_iri("BIOP/abba_python") == "https://github.com/BIOP/abba_python"
    assert github_account_iri("not a handle") is None


def test_canonical_account_reference_handles_composites_and_leaves_repositories() -> None:
    assert (
        canonical_account_reference("https://github.com/romainGuiet__https://github.com/BIOP")
        == "https://github.com/romainguiet__https://github.com/biop"
    )
    assert canonical_account_reference("https://github.com/BIOP/abba_python") == "https://github.com/BIOP/abba_python"
    assert (
        canonical_account_reference("https://github.com/RomainGuiet__https://github.com/BIOP/abba_python")
        == "https://github.com/romainguiet__https://github.com/BIOP/abba_python"
    )
    assert canonical_account_reference("https://orcid.org/0000-0002-1825-0097") == "https://orcid.org/0000-0002-1825-0097"


def test_canonical_account_reference_lowercases_github_profile_iris_only() -> None:
    assert canonical_account_reference("urn:pulse:profile:github:HapeMask") == "urn:pulse:profile:github:hapemask"
    assert canonical_account_reference("urn:pulse:org-profile:github:BIOP") == "urn:pulse:org-profile:github:biop"
    assert canonical_account_reference("urn:pulse:profile:gitlab:HapeMask") == "urn:pulse:profile:gitlab:HapeMask"
    assert (
        canonical_account_reference("urn:pulse:profile:github:enterprise.example:HapeMask")
        == "urn:pulse:profile:github:enterprise.example:HapeMask"
    )


def test_a_person_without_an_account_still_meets_the_lowercase_organization() -> None:
    # A person known by neither a GitHub account nor an ORCID iD is a urn:pulse id.
    person = "urn:pulse:7d1f6c0e-2b9a-4d47-9a5e-0c3b2f1e8a11"
    assert canonical_account_reference(f"{person}__https://github.com/BIOP") == (
        f"{person}__https://github.com/biop"
    )


def test_resolvers_mint_lowercase_account_iris() -> None:
    assert resolve_person_id({"pulse:githubUsername": "https://github.com/RomainGuiet"}) == (
        "https://github.com/romainguiet",
        "pulse:githubUsername",
    )
    assert resolve_organization_id({"pulse:githubOrganizationHandle": "@BIOP"}) == (
        "https://github.com/biop",
        "pulse:githubOrganizationHandle",
    )
    existing = {
        "id": "https://github.com/BIOP",
        "idSource": "pulse:githubOrganizationHandle",
        "pulse:githubOrganizationHandle": "https://github.com/BIOP",
    }
    assert resolve_organization_id(existing)[0] == "https://github.com/biop"
    repo = {"pulse:githubRepositoryHandle": "BIOP/abba_python"}
    assert resolve_repository_id(repo)[0] == "https://github.com/BIOP/abba_python"
    # ORCID still wins over a GitHub handle.
    person = {
        "pulse:orcidIdentifier": "0000-0002-1825-0097",
        "pulse:githubUsername": "https://github.com/X",
    }
    assert resolve_person_id(person)[1] == "pulse:orcid"


def test_profile_iri_lowercases_github_handles_only() -> None:
    assert profile_iri("pulse:GitHub", "BIOP", kind="org-profile") == "urn:pulse:org-profile:github:biop"
    assert profile_iri("pulse:Infoscience", "AbC") == "urn:pulse:profile:infoscience:AbC"


def _org(identifier: str, name: str, handle: str) -> dict[str, Any]:
    return {
        "id": identifier,
        "type": "org:Organization",
        "schema:name": name,
        "pulse:githubOrganizationHandle": handle,
        "identifiers": {"pulse:githubOrganizationHandle": handle},
    }


def test_case_variants_of_one_account_become_one_entity() -> None:
    upper = _org("https://github.com/BIOP", "BioImaging And Optics Platform", "https://github.com/BIOP")
    lower = _org("https://github.com/biop", "BIOP", "https://github.com/biop")
    person = {
        "id": "https://github.com/romainGuiet",
        "type": "schema:Person",
        "pulse:githubUsername": "https://github.com/romainGuiet",
        "org:hasMembership": ["https://github.com/romainGuiet__https://github.com/BIOP"],
    }
    membership = {
        "id": "https://github.com/romainGuiet__https://github.com/BIOP",
        "type": "org:Membership",
        "org:organization": "https://github.com/BIOP",
        "_person_ref": "https://github.com/romainGuiet",
        "identifiers": {"pulse:composite": "https://github.com/romainGuiet__https://github.com/BIOP"},
    }
    repo = {
        "id": "https://github.com/BIOP/abba_python",
        "type": "schema:SoftwareSourceCode",
        "pulse:ownedBy": {"@id": "https://github.com/BIOP"},
    }
    assembled = AssembledOutput(root_entity=repo, related_entities=[upper, lower, person, membership])

    out, warnings = canonicalize_github_accounts(assembled)

    ids = [e["id"] for e in out.related_entities]
    assert ids.count("https://github.com/biop") == 1
    assert "https://github.com/BIOP" not in ids
    org = next(e for e in out.related_entities if e["id"] == "https://github.com/biop")
    assert org["schema:name"] == "BioImaging And Optics Platform"  # first copy wins
    assert org["pulse:githubOrganizationHandle"] == "https://github.com/BIOP"  # spelling kept
    assert out.root_entity["id"] == "https://github.com/BIOP/abba_python"
    assert out.root_entity["pulse:ownedBy"] == {"@id": "https://github.com/biop"}
    person_out = next(e for e in out.related_entities if e.get("type") == "schema:Person")
    assert person_out["id"] == "https://github.com/romainguiet"
    assert person_out["pulse:githubUsername"] == "https://github.com/romainGuiet"
    assert person_out["org:hasMembership"] == ["https://github.com/romainguiet__https://github.com/biop"]
    membership_out = next(e for e in out.related_entities if e.get("type") == "org:Membership")
    assert membership_out["id"] == "https://github.com/romainguiet__https://github.com/biop"
    assert membership_out["identifiers"]["pulse:composite"] == membership_out["id"]
    assert membership_out["_person_ref"] == "https://github.com/romainGuiet"  # internal, untouched
    assert any("merged 2 entities" in w for w in warnings)


# --- @handle mentions -----------------------------------------------------------


def test_only_standalone_at_handles_count() -> None:
    readme = (
        '<img src="https://cdn.jsdelivr.net/npm/simple-icons@3.1.0/icons/twitter.svg" /> '
        "PhD @ucl, now @HuggingFace. Mail: someone@epfl.ch. Python@3.11, logo@2x.png, @epfl.ch"
    )
    assert find_at_handles(readme) == ["ucl", "HuggingFace"]
    assert find_at_handles("@TheochemUI, @lab-cosmo") == ["TheochemUI", "lab-cosmo"]
    assert find_at_handles(None) == []


def test_company_resolver_ignores_a_package_version_in_a_readme() -> None:
    person = {
        "_company": "@line",
        "_profile_readme": "![](https://cdn.jsdelivr.net/npm/simple-icons@3.1.0/icons/kaggle.svg)",
    }
    assert _extract_at_handles(person) == ["line"]


# --- ROR record names -------------------------------------------------------------


class _Ror:
    def __init__(self, records: dict[str, dict[str, Any]], *, fail: bool = False) -> None:
        self.records = records
        self.fail = fail
        self.calls: list[str] = []

    def get_organization(self, ror_id: str) -> dict[str, Any]:
        self.calls.append(ror_id)
        if self.fail:
            raise RuntimeError("offline")
        return self.records[ror_id]


class _Providers:
    def __init__(self, ror: Any) -> None:
        self.ror = ror


META = "https://ror.org/01zbnvs85"


def _meta_org(name: str, *, identifier: str = META) -> dict[str, Any]:
    return {"id": identifier, "type": "org:Organization", "schema:name": name, "pulse:ror": META}


def test_ror_organization_takes_the_record_name() -> None:
    ror = _Ror({META: {"id": META, "name": "Meta (United States)"}})
    assembled = AssembledOutput(root_entity=None, related_entities=[_meta_org("Meta")])

    out, warnings = asyncio.run(name_ror_organizations(assembled, providers=_Providers(ror)))

    org = out.related_entities[0]
    assert org["schema:name"] == "Meta (United States)"
    assert org["_original_name"] == "Meta"
    assert ror.calls == [META]
    assert warnings


def test_late_resolved_uuid_org_is_named_from_its_ror_identifier() -> None:
    ror = _Ror({META: {"id": META, "name": "Meta (United States)"}})
    org = _meta_org("Meta", identifier="7f1d1e9a-0000-4000-8000-000000000000")
    out, _ = asyncio.run(
        name_ror_organizations(
            AssembledOutput(root_entity=None, related_entities=[org]), providers=_Providers(ror),
        ),
    )
    assert out.related_entities[0]["schema:name"] == "Meta (United States)"


def test_ror_name_stays_when_the_record_cannot_be_fetched() -> None:
    assembled = AssembledOutput(root_entity=None, related_entities=[_meta_org("Meta")])
    out, warnings = asyncio.run(
        name_ror_organizations(assembled, providers=_Providers(_Ror({}, fail=True))),
    )
    assert out.related_entities[0]["schema:name"] == "Meta"
    assert warnings == []


def test_non_ror_organizations_are_left_alone() -> None:
    org = _org("https://github.com/biop", "BIOP", "https://github.com/BIOP")
    ror = _Ror({})
    out, _ = asyncio.run(
        name_ror_organizations(
            AssembledOutput(root_entity=None, related_entities=[org]), providers=_Providers(ror),
        ),
    )
    assert out.related_entities[0]["schema:name"] == "BIOP"
    assert ror.calls == []


# --- evidence -----------------------------------------------------------------------


def test_reasons_are_not_percent_encoded() -> None:
    reason = (
        "Kept self-declared Membership 'https://github.com/cafeal__https://ror.org/048z62t22' "
        "(person='Junki Ishikawa'; see https://ror.org/01zbnvs85)."
    )
    assert _safe(reason) == reason
    # Redaction still applies.
    assert "secret-value" not in _safe("https://api.example.org/x?token=secret-value")
    assert "someone@epfl.ch" not in _safe("https://example.org/u/someone@epfl.ch")


def test_github_url_case_variants_share_an_identity_form() -> None:
    assert "https://github.com/biop" in _id_forms("https://github.com/BIOP")
    assert not [f for f in _id_forms("https://github.com/biop") if f.startswith("https://")]


def test_a_statement_cites_a_repeated_lookup_once() -> None:
    trace = EvidenceTrace("run-1")
    first = trace.start_query("ror_rag.search", {"query": "Meta"})
    second = trace.start_query("ror_rag.search", {"query": "Meta"})
    other = trace.start_query("ror_rag.search", {"query": "Meta Reality Labs"})
    for query in (first, second, other):
        query["status"] = "success"
        query["result_digest"] = "same" if query is not other else "different"
    distinct = trace._distinct_queries([first["id"], second["id"], other["id"]], set())
    assert distinct == [first["id"], other["id"]]


# --- an Infoscience unit is named by Infoscience ---------------------------------

VITA = "https://infoscience.epfl.ch/entities/orgunit/8e3c94ac-a7ba-4206-9688-a73c59b5fc67"


def test_an_infoscience_unit_takes_its_infoscience_name() -> None:
    unit = {
        "id": VITA, "type": "org:Organization", "schema:name": "VITA lab at EPFL",
        "_infoscience_name": "Visual lntelligence for Transportation",
    }
    ror_org = {
        "id": "https://ror.org/02s376052", "type": "org:Organization", "schema:name": "EPFL",
        "_infoscience_name": "EPFL",
    }
    github_org = {
        "id": "https://github.com/vita-epfl", "type": "org:Organization",
        "schema:name": "VITA lab at EPFL", "_infoscience_name": "Visual lntelligence for Transportation",
    }
    assembled = AssembledOutput(
        root_entity={"id": "https://github.com/vita-epfl/tool", "type": "schema:SoftwareSourceCode"},
        related_entities=[unit, ror_org, github_org],
    )
    assembled, warnings = name_infoscience_units(assembled)
    unit, ror_org, github_org = assembled.related_entities
    # Infoscience's own spelling, typo included: the registry names the unit.
    assert unit["schema:name"] == "Visual lntelligence for Transportation"
    assert unit["_original_name"] == "VITA lab at EPFL"
    # A ROR organization is named by ROR; a GitHub organization keeps its name.
    assert ror_org["schema:name"] == "EPFL"
    assert github_org["schema:name"] == "VITA lab at EPFL"
    assert len(warnings) == 1


def test_the_org_resolver_finds_the_unit_name_among_its_lookups() -> None:
    org = {"identifiers": {"pulse:infoscienceOrganizationIdentifier": VITA}}
    pre_fetched = {"infoscience_orgunit_hits": [
        {"name": "Other lab", "infoscienceOrgUnitIdentifier": "00000000-aaaa-4bbb-8ccc-dddddddddddd"},
        {"name": "Visual lntelligence for Transportation",
         "infoscienceOrgUnitIdentifier": "8e3c94ac-a7ba-4206-9688-a73c59b5fc67"},
    ]}
    assert _infoscience_unit_name(org, pre_fetched) == "Visual lntelligence for Transportation"
    assert _infoscience_unit_name(org, {"infoscience_orgunit_hits": []}) is None


_VITA_HIT = {
    "id": "4cac8d10-1387-56bd-8ccd-c59e5403c495", "score": 0.82, "collection": "organizations",
    "org_uuid": VITA, "name": "Visual lntelligence for Transportation", "acronym": "VITA",
    "infoscience_url": VITA,
}


def test_a_lookup_remembers_the_name_of_each_record_it_returned() -> None:
    from git_metadata_extractor.observation.evidence import _record_names

    other = {**_VITA_HIT, "name": "Visual Intelligence and Learning Lab",
             "infoscience_url": VITA.replace("8e3c94ac", "8f5de1fa"), "org_uuid": None}
    names = _record_names([_VITA_HIT, other])
    assert names[VITA] == "Visual lntelligence for Transportation"
    assert names[VITA.replace("8e3c94ac", "8f5de1fa")] == "Visual Intelligence and Learning Lab"
    # A record naming two different URLs of its own is not attributable.
    assert _record_names({"name": "x", "url": "https://a.org", "infoscience_url": VITA}) == {}


def test_a_unit_the_model_found_with_its_own_search_takes_that_name() -> None:
    from git_metadata_extractor.observation.evidence import _record_names
    from git_metadata_extractor.observation.query_log import QueryLog, query_log_var
    from git_metadata_extractor.pipeline.stages.refine_with_llm import _infoscience_unit_name

    log = QueryLog("run-1", "vita-epfl/hybrid-feature-fusion")
    token = query_log_var.set(log)
    try:
        query = log.evidence.start_query("infoscience_rag.search", {"query": "VITA"})
        query.update(status="success", result_digest="d", names=_record_names([_VITA_HIT]))
        org = {"identifiers": {"pulse:infoscienceOrganizationIdentifier": VITA}}
        assert _infoscience_unit_name(org, {"infoscience_orgunit_hits": []}) == (
            "Visual lntelligence for Transportation"
        )
    finally:
        query_log_var.reset(token)
