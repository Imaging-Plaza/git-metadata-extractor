"""Tests for `resolve_company_to_ror` stage + its `api.py` wiring.

Heavy live-provider behaviour (the 857-triple / ~3% FP characterization)
was validated by the stage author on a real ROR Qdrant. These tests
exercise:

  - Pure helpers (`_clean_query`, `_split_joint`, `_accept`).
  - Per-person mutation: confident hit stamps `schema:affiliation`;
    low-score / wrong-type / ambiguous hits don't.
  - Idempotency: re-running on already-stamped persons.
  - Joint affiliation strings (`X / Y`, `@a, @b, @c`).
  - The `V2_RESOLVE_COMPANY_TO_ROR` env flag — defaults on, opt-out off.
  - End-to-end stage entry uses a stub provider so no Qdrant is touched.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from git_metadata_extractor.pipeline.stages.models import ReconciledEntities
from git_metadata_extractor.pipeline.stages.resolve_company_to_ror import (
    GME_INTERNAL_COMPANY,
    CompanyAffiliationResult,
    _accept,
    _clean_query,
    _split_joint,
    _strip_country,
    run_resolve_company_to_ror_stage,
)


def _memberships(reconciled: ReconciledEntities) -> list[dict[str, Any]]:
    return reconciled.entities.get("memberships") or []


def _organizations(reconciled: ReconciledEntities) -> list[dict[str, Any]]:
    return reconciled.entities.get("organizations") or []


def _membership_org_ids(reconciled: ReconciledEntities, *, person_id: str) -> list[str]:
    """Return the ROR org ids attached to ``person_id`` via Memberships."""
    out: list[str] = []
    for m in _memberships(reconciled):
        composite = m.get("id", "")
        if composite.startswith(f"{person_id}__"):
            org_ref = m.get("org:organization")
            if isinstance(org_ref, str):
                out.append(org_ref)
    return out


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_clean_query_strips_handle_punct_and_collapses_whitespace():
    assert _clean_query("@google") == "google"
    assert _clean_query("Google Inc.") == "Google Inc"
    assert _clean_query("  EPFL,  ") == "EPFL"
    assert _clean_query("Google  Research") == "Google Research"


def test_split_joint_recognises_handle_lists_but_keeps_inc_suffix():
    # Slash separator → two parts.
    assert _split_joint("Google / DeepMind") == ["Google", "DeepMind"]
    # Semicolon → two parts.
    assert _split_joint("A; B") == ["A", "B"]
    # Comma list with at least one `@` handle → split on commas.
    assert _split_joint("NTU, UC Berkeley, @google") == [
        "NTU", "UC Berkeley", "@google",
    ]
    # Comma list without any `@` handle → keep as one (`Google, Inc.` shape).
    assert _split_joint("Google, Inc.") == ["Google, Inc."]


def test_strip_country_removes_trailing_parens():
    assert _strip_country("ETH Zurich (Switzerland)") == "ETH Zurich"
    assert _strip_country("EPFL  ") == "EPFL"
    assert _strip_country("") == ""


def test_accept_rejects_low_score():
    hits = [{"score": 0.5, "types": ["education"], "name": "Anything"}]
    winner, reason = _accept(hits, "anything")
    assert winner is None
    assert "0.50 < 0.55" in reason


def test_accept_rejects_non_org_types():
    hits = [{"score": 0.9, "types": ["other"], "name": "Anything"}]
    winner, reason = _accept(hits, "anything")
    assert winner is None
    assert "not a research org" in reason


def test_accept_accepts_clear_top_with_score_gap():
    hits = [
        {"score": 0.9, "types": ["education"], "name": "EPFL", "ror_id": "https://ror.org/02s376052"},
        {"score": 0.7, "types": ["education"], "name": "Other", "ror_id": "https://ror.org/other"},
    ]
    winner, reason = _accept(hits, "EPFL")
    assert winner is not None
    assert winner["ror_id"] == "https://ror.org/02s376052"
    assert "0.20" in reason  # gap


def test_accept_invokes_exact_name_override_when_gap_too_small():
    """`OpenAI` vs `OpenAI Foundation` with a tiny gap — the exact-name
    rule rescues the canonical match."""
    hits = [
        {"score": 0.91, "types": ["company"], "name": "OpenAI", "ror_id": "https://ror.org/openai"},
        {"score": 0.90, "types": ["company"], "name": "OpenAI Foundation", "ror_id": "https://ror.org/other"},
    ]
    winner, reason = _accept(hits, "openai")
    assert winner is not None
    assert "exact-name override" in reason


def test_accept_rejects_when_gap_small_and_name_does_not_match():
    hits = [
        {"score": 0.91, "types": ["company"], "name": "Calico", "ror_id": "https://ror.org/calico"},
        {"score": 0.90, "types": ["company"], "name": "GamesThatWork", "ror_id": "https://ror.org/other"},
    ]
    winner, reason = _accept(hits, "google")  # query doesn't match either
    assert winner is None
    assert "not named in the text" in reason


# ---------------------------------------------------------------------------
# Stage entry with a stub provider
# ---------------------------------------------------------------------------


class _StubProvider:
    """Lookup table: cleaned query → list of hit dicts."""

    def __init__(self, hits: dict[str, list[dict[str, Any]]]) -> None:
        self._hits = hits
        self.queries: list[str] = []

    async def search(
        self,
        *,
        query: str,
        scope_mode: str = "worldwide",
        top_k: int = 5,
        rerank: bool = False,
    ) -> list[dict[str, Any]]:
        self.queries.append(query)
        return list(self._hits.get(query, []))


def _run(reconciled: ReconciledEntities, provider: Any) -> CompanyAffiliationResult:
    return asyncio.run(
        run_resolve_company_to_ror_stage(reconciled=reconciled, provider=provider),
    )


@pytest.mark.parametrize(
    "key",
    [
        "_company",  # rule-based agent shape — what the pipeline really carries
        "gme-internal:company",  # jsonld-build mid-form
        GME_INTERNAL_COMPANY,  # full IRI — post-hoc SPARQL shape
    ],
)
def test_stage_reads_company_under_every_key_shape(key):
    """The stage must work whether the Person dict carries the company
    under `_company` (in-pipeline), `gme-internal:company` (post jsonld-build
    rewrite), or the full IRI (post-hoc SPARQL graph)."""
    reconciled = ReconciledEntities(
        entities={
            "persons": [
                {"id": "p1", key: "Google"},
            ],
        },
    )
    provider = _StubProvider(
        hits={
            "Google": [
                {"score": 0.92, "types": ["company"], "name": "Google", "ror_id": "https://ror.org/00njsd438"},
                {"score": 0.50, "types": ["company"], "name": "Calico", "ror_id": "https://ror.org/calico"},
            ],
        },
    )
    result = _run(reconciled, provider)
    # The Person dict is left alone — no `schema:affiliation` written.
    person = reconciled.entities["persons"][0]
    assert "schema:affiliation" not in person
    assert "http://schema.org/affiliation" not in person
    # Affiliation is modelled as a Membership pointing to the resolved Org.
    assert _membership_org_ids(reconciled, person_id="p1") == [
        "https://ror.org/00njsd438",
    ]
    # The resolver also mints a minimal Organization stub for the ROR.
    org_ids = {o["id"] for o in _organizations(reconciled)}
    assert "https://ror.org/00njsd438" in org_ids
    assert result.persons_resolved == 1
    assert result.memberships_created == 1
    assert result.organizations_created == 1
    assert result.queries_accepted == 1


def test_stage_skips_low_confidence():
    reconciled = ReconciledEntities(
        entities={
            "persons": [
                {"id": "p1", GME_INTERNAL_COMPANY: "Something"},
            ],
        },
    )
    provider = _StubProvider(
        hits={
            "Something": [
                {"score": 0.40, "types": ["company"], "name": "Something Co"},
            ],
        },
    )
    result = _run(reconciled, provider)
    # Below-threshold hit produces zero Memberships / Orgs.
    assert _memberships(reconciled) == []
    assert _organizations(reconciled) == []
    assert result.persons_resolved == 0
    assert result.memberships_created == 0
    assert any("< 0.55" in reason for reason in result.rejection_reasons)


def test_stage_filters_non_org_strings_without_querying():
    reconciled = ReconciledEntities(
        entities={
            "persons": [
                {"id": "p1", GME_INTERNAL_COMPANY: "freelance"},
                {"id": "p2", GME_INTERNAL_COMPANY: "@self-employed"},
            ],
        },
    )
    provider = _StubProvider(hits={})
    result = _run(reconciled, provider)
    assert provider.queries == []  # nothing was searched
    assert result.persons_resolved == 0


def test_stage_resolves_joint_affiliations_into_a_list():
    reconciled = ReconciledEntities(
        entities={
            "persons": [
                {"id": "p1", GME_INTERNAL_COMPANY: "EPFL / ETH Zurich"},
            ],
        },
    )
    provider = _StubProvider(
        hits={
            "EPFL": [
                {"score": 0.95, "types": ["education"], "name": "EPFL", "ror_id": "https://ror.org/02s376052"},
                {"score": 0.40, "types": ["education"], "name": "Other"},
            ],
            "ETH Zurich": [
                {"score": 0.95, "types": ["education"], "name": "ETH Zurich", "ror_id": "https://ror.org/05a28rw58"},
                {"score": 0.40, "types": ["education"], "name": "Other"},
            ],
        },
    )
    _run(reconciled, provider)
    # Joint affiliations produce one Membership per resolved org, all
    # linked to the same person.
    assert sorted(_membership_org_ids(reconciled, person_id="p1")) == [
        "https://ror.org/02s376052",
        "https://ror.org/05a28rw58",
    ]
    org_ids = {o["id"] for o in _organizations(reconciled)}
    assert "https://ror.org/02s376052" in org_ids
    assert "https://ror.org/05a28rw58" in org_ids


def test_stage_is_idempotent_on_re_run():
    """Re-running on a person whose Membership already exists is a
    no-op: no duplicate Memberships or Organization stubs."""
    reconciled = ReconciledEntities(
        entities={
            "persons": [
                {"id": "p1", GME_INTERNAL_COMPANY: "Google"},
            ],
        },
    )
    provider = _StubProvider(
        hits={
            "Google": [
                {"score": 0.92, "types": ["company"], "name": "Google", "ror_id": "https://ror.org/00njsd438"},
            ],
        },
    )
    _run(reconciled, provider)
    memberships_first = list(_memberships(reconciled))
    orgs_first = list(_organizations(reconciled))
    _run(reconciled, provider)
    memberships_second = list(_memberships(reconciled))
    orgs_second = list(_organizations(reconciled))
    # Same composite id ⇒ no second Membership; same ROR ⇒ no second Org.
    assert [m["id"] for m in memberships_second] == [m["id"] for m in memberships_first]
    assert [o["id"] for o in orgs_second] == [o["id"] for o in orgs_first]
    assert len(memberships_second) == 1
    assert len(orgs_second) == 1


# ---------------------------------------------------------------------------
# api.py env-flag wiring
# ---------------------------------------------------------------------------


def test_api_env_flag_defaults_on(monkeypatch):
    from git_metadata_extractor.api import _helpers as v2_api

    monkeypatch.delenv("V2_RESOLVE_COMPANY_TO_ROR", raising=False)
    assert v2_api._resolve_company_to_ror_enabled() is True


@pytest.mark.parametrize("value", ["false", "FALSE", "0", "no", "off", "n", "f"])
def test_api_env_flag_recognises_off_values(value, monkeypatch):
    from git_metadata_extractor.api import _helpers as v2_api

    monkeypatch.setenv("V2_RESOLVE_COMPANY_TO_ROR", value)
    assert v2_api._resolve_company_to_ror_enabled() is False


@pytest.mark.parametrize("value", ["true", "1", "yes", "on", "anything-else"])
def test_api_env_flag_treats_other_values_as_on(value, monkeypatch):
    """Anything that isn't an explicit off-value keeps the stage on."""
    from git_metadata_extractor.api import _helpers as v2_api

    monkeypatch.setenv("V2_RESOLVE_COMPANY_TO_ROR", value)
    assert v2_api._resolve_company_to_ror_enabled() is True


# ---------------------------------------------------------------------------
# Name evidence, shared acronyms and handles
# ---------------------------------------------------------------------------


def _hit(  # noqa: PLR0913 - one keyword per ROR field
    name: str,
    score: float,
    ror: str,
    *,
    aliases: str = "",
    acronyms: str = "",
    location: str = "",
) -> dict[str, Any]:
    """A hit shaped like the sources service returns it: aliases, acronyms and
    location only exist as labelled lines of the snippet."""
    lines = [name]
    if aliases:
        lines.append(f"Aliases: {aliases}")
    if acronyms:
        lines.append(f"Acronyms: {acronyms}")
    if location:
        lines.append(f"Location: {location}")
    return {
        "name": name,
        "score": score,
        "types": ["education"],
        "ror_id": f"https://ror.org/{ror}",
        "snippet": "\n".join(lines),
    }


SAN_DIEGO = _hit(
    "San Diego Supercomputer Center", 0.66, "04mg3nk07",
    acronyms="SDSC", location="San Diego, California, United States",
)
SWISS = _hit(
    "Swiss Data Science Center", 0.64, "02hdt9m26",
    acronyms="SDSC", location="Lausanne, Vaud, Switzerland",
)


def _resolve(company: str, hits: list[dict[str, Any]], location: str | None = None) -> list[str]:
    person: dict[str, Any] = {"id": "p1", "_company": company}
    if location:
        person["_location"] = location
    reconciled = ReconciledEntities(entities={"persons": [person]})
    _run(reconciled, _StubProvider(hits={_clean_query(company): hits}))
    return _membership_org_ids(reconciled, person_id="p1")


def test_moderate_score_is_accepted_when_the_name_is_in_the_text():
    oxford = _hit("University of Oxford", 0.61, "052gg0110")
    assert _resolve("University of Oxford, Dept. of Statistics", [oxford]) == [
        "https://ror.org/052gg0110",
    ]
    qualcomm = _hit("Qualcomm (United States)", 0.63, "002zrf773", aliases="Qualcomm Inc.")
    assert _resolve("Qualcomm AI Research", [qualcomm]) == ["https://ror.org/002zrf773"]


def test_a_hit_the_text_does_not_name_is_rejected_at_any_score():
    other = _hit("Institute of Computer Vision", 0.61, "0000000x1")
    assert _resolve("Freelance vision engineer", [other]) == []
    other["score"] = 0.95
    assert _resolve("Freelance vision engineer", [other]) == []


def test_a_text_naming_a_university_is_not_a_company_of_that_name():
    # ROR's "Heidelberg (Poland)" is a company; "Universität Heidelberg" names
    # a university.
    company = {**_hit("Heidelberg (Poland)", 0.80, "05xcp0f40"), "types": ["company"]}
    assert _resolve("Universität Heidelberg", [company]) == []
    assert _resolve("Heidelberg", [company]) == ["https://ror.org/05xcp0f40"]


def test_handle_needs_the_higher_score_even_when_the_name_matches():
    epfl = _hit("EPFL", 0.62, "02s376052")
    assert _resolve("@EPFL-Open-Science", [epfl]) == []
    assert _resolve("EPFL Open Science", [epfl]) == ["https://ror.org/02s376052"]


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("Zürich, Switzerland", ["https://ror.org/02hdt9m26"]),
        ("San Diego, CA", ["https://ror.org/04mg3nk07"]),
        ("Berlin, Germany", []),
        (None, []),
    ],
)
def test_shared_acronym_is_settled_only_by_the_persons_location(location, expected):
    assert _resolve("SDSC", [SAN_DIEGO, SWISS], location) == expected


def test_shared_acronym_does_not_matter_when_the_full_name_is_given():
    text = "San Diego Supercomputer Center (SDSC)"
    assert _resolve(text, [SAN_DIEGO, {**SWISS, "score": 0.5}]) == [
        "https://ror.org/04mg3nk07",
    ]


def test_same_acronym_resolves_per_person_with_one_search():
    reconciled = ReconciledEntities(
        entities={
            "persons": [
                {"id": "p1", "_company": "SDSC", "_location": "Lausanne"},
                {"id": "p2", "_company": "SDSC", "_location": "San Diego"},
                {"id": "p3", "_company": "SDSC"},
            ],
        },
    )
    provider = _StubProvider(hits={"SDSC": [SAN_DIEGO, SWISS]})
    result = _run(reconciled, provider)
    assert provider.queries == ["SDSC"]
    assert _membership_org_ids(reconciled, person_id="p1") == ["https://ror.org/02hdt9m26"]
    assert _membership_org_ids(reconciled, person_id="p2") == ["https://ror.org/04mg3nk07"]
    assert _membership_org_ids(reconciled, person_id="p3") == []
    assert (result.queries_attempted, result.queries_accepted) == (1, 1)


CNRS_FRANCE = _hit(
    "Centre National de la Recherche Scientifique", 0.73, "02feahw73",
    acronyms="CNRS", location="Paris, Île-de-France, France",
)
CNRS_LEBANON = _hit(
    "National Council for Scientific Research", 0.66, "01h3p4f56",
    acronyms="CNRS", location="Beirut, Beyrouth, Lebanon",
)


def test_shared_acronym_goes_to_the_clearly_best_known_holder_without_other_evidence():
    assert _resolve("CNRS", [CNRS_FRANCE, CNRS_LEBANON]) == ["https://ror.org/02feahw73"]
    assert _resolve("CNRS", [CNRS_FRANCE, CNRS_LEBANON], "Copenhagen") == [
        "https://ror.org/02feahw73",
    ]
    assert _resolve("CNRS", [CNRS_FRANCE, CNRS_LEBANON], "Beirut") == [
        "https://ror.org/01h3p4f56",
    ]


def test_shared_acronym_goes_to_the_holder_already_in_the_graph():
    better_known = {**SAN_DIEGO, "score": 0.75}
    person: dict[str, Any] = {"id": "p1", "_company": "SDSC"}
    reconciled = ReconciledEntities(
        entities={
            "persons": [person],
            "organizations": [{"id": "https://ror.org/02hdt9m26", "type": "org:Organization"}],
        },
    )
    _run(reconciled, _StubProvider(hits={"SDSC": [better_known, SWISS]}))
    assert _membership_org_ids(reconciled, person_id="p1") == ["https://ror.org/02hdt9m26"]


def test_a_country_is_not_the_organisation_named_after_it():
    # A bio "From Tokyo, Japan." made the Research Institute of Japan an
    # employer: its one distinctive word is the country it is in.
    institute = _hit("Research Institute of Japan", 0.70, "052q6w778", location="Tokyo, Japan")
    assert _resolve("Japan", [institute]) == []
    winner, reason = _accept([institute], "Japan")
    assert winner is None
    assert "country" in reason
    assert _resolve("Research Institute of Japan", [institute]) == ["https://ror.org/052q6w778"]


def test_an_acronym_inside_a_one_word_brand_does_not_name_the_record():
    # WojciechMazur's company "VirtusLab" took the Inria facility VIRTUS.
    hits = [_hit("VIRTUS: Nous, virtuels", 0.80, "03p28de55", acronyms="VIRTUS", location="Rennes, Brittany, France")]
    winner, reason = _accept(hits, "VirtusLab")
    assert winner is None
    assert "not named" in reason
