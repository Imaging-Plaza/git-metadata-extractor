"""An organization identified by ROR is named from its ROR record, never its IRI.

The LLM bio resolver returns only a ROR IRI (its reason is a bio quote), so a
new organization takes its name and type from the ROR record. Without a record
(no lookup available, lookup failed, record without a name) nothing is added.
An organization already in the graph needs no lookup.
"""

# ruff: noqa: SLF001 - the tests exercise the stage's private writers directly

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

from git_metadata_extractor.agents.llm.refiners.bio_resolver import BioResolverPatch
from git_metadata_extractor.agents.llm.refiners.rescue.agent import (
    RescueDecision,
    RescueRefinerOutput,
)
from git_metadata_extractor.pipeline.stages import refine_with_llm as stage
from git_metadata_extractor.pipeline.stages.models import ReconciledEntities
from git_metadata_extractor.pipeline.stages.resolve_bio_to_ror_llm import (
    BioLLMAffiliationResult,
    run_resolve_bio_to_ror_llm_stage,
)
from git_metadata_extractor.pipeline.stages.resolve_company_to_ror import (
    _build_org_stub,
    _materialise,
)

PERSON = "https://github.com/alice"
ROR = "https://ror.org/02s376052"


class _Agent:
    def __init__(self, ror: str = ROR) -> None:
        self._ror = ror

    async def run(self, **_: Any) -> BioResolverPatch:
        return BioResolverPatch(
            pulse_ror=self._ror,
            reason="Research engineer at EPFL",
            confidence=0.92,
        )


class _Rag:
    async def search(self, *_: Any, **__: Any) -> list[dict[str, Any]]:
        return []


class _Ror:
    def __init__(self, record: Any) -> None:
        self._record = record
        self.calls: list[str] = []

    def get_organization(self, ror_id: str) -> dict[str, Any]:
        self.calls.append(ror_id)
        if isinstance(self._record, BaseException):
            raise self._record
        return self._record


def _reconciled(
    *,
    organizations: list[dict[str, Any]] | None = None,
) -> ReconciledEntities:
    entities: dict[str, Any] = {
        "persons": [
            {
                "id": PERSON,
                "type": "schema:Person",
                "_bio": "Research engineer at EPFL",
            },
        ],
    }
    if organizations is not None:
        entities["organizations"] = organizations
    return ReconciledEntities(entities=entities)


def _run(
    reconciled: ReconciledEntities,
    *,
    ror_provider: Any,
    agent: Any = None,
) -> BioLLMAffiliationResult:
    return asyncio.run(
        run_resolve_bio_to_ror_llm_stage(
            reconciled=reconciled,
            provider=_Rag(),
            agent=agent or _Agent(),
            max_concurrency=1,
            ror_provider=ror_provider,
        ),
    )


EPFL_RECORD = {
    "id": ROR,
    "name": "École Polytechnique Fédérale de Lausanne",
    "types": ["education", "funder"],
}


def test_new_organization_is_named_and_typed_from_its_ror_record() -> None:
    reconciled = _reconciled()
    ror = _Ror(EPFL_RECORD)
    result = _run(reconciled, ror_provider=ror)
    assert ror.calls == [ROR]
    assert result.memberships_created == 1
    assert result.organizations_created == 1
    [org] = reconciled.entities["organizations"]
    assert org["id"] == ROR
    assert org["schema:name"] == "École Polytechnique Fédérale de Lausanne"
    assert org["pulse:OrganizationType"] == "pulse:University"
    assert [m["org:organization"] for m in reconciled.entities["memberships"]] == [ROR]


def test_without_a_ror_lookup_nothing_is_added() -> None:
    reconciled = _reconciled()
    result = _run(reconciled, ror_provider=None)
    assert result.memberships_created == 0
    assert not reconciled.entities.get("organizations")
    assert not reconciled.entities.get("memberships")
    assert any(
        f"{ROR} not added" in w and "no ROR record lookup" in w and PERSON in w
        for w in result.warnings
    )


def test_a_failed_lookup_adds_nothing() -> None:
    reconciled = _reconciled()
    result = _run(reconciled, ror_provider=_Ror(RuntimeError("ROR is down")))
    assert result.memberships_created == 0
    assert not reconciled.entities.get("organizations")
    assert any("ROR record lookup failed: ROR is down" in w for w in result.warnings)


def test_a_record_without_a_name_adds_nothing() -> None:
    reconciled = _reconciled()
    result = _run(reconciled, ror_provider=_Ror({"id": ROR, "name": "", "types": []}))
    assert result.memberships_created == 0
    assert not reconciled.entities.get("organizations")
    assert any("the ROR record has no name" in w for w in result.warnings)


def test_a_record_for_another_id_adds_nothing() -> None:
    reconciled = _reconciled()
    record = {
        "id": "https://ror.org/05a28rw58",
        "name": "ETH Zurich",
        "types": ["education"],
    }
    result = _run(reconciled, ror_provider=_Ror(record))
    assert result.memberships_created == 0
    assert not reconciled.entities.get("organizations")


def test_an_organization_already_in_the_graph_needs_no_lookup() -> None:
    existing = {
        "id": ROR,
        "type": "org:Organization",
        "schema:name": "EPFL",
        "identifiers": {"pulse:ror": ROR},
    }
    reconciled = _reconciled(organizations=[existing])
    ror = _Ror(RuntimeError("must not be called"))
    result = _run(reconciled, ror_provider=ror)
    assert ror.calls == []
    assert result.memberships_created == 1
    assert result.organizations_created == 0
    assert reconciled.entities["organizations"] == [existing]
    assert reconciled.entities["persons"][0]["org:hasMembership"] == [
        f"{PERSON}__{ROR}",
    ]


def test_a_value_that_is_not_a_ror_iri_is_never_looked_up() -> None:
    reconciled = _reconciled()
    ror = _Ror(EPFL_RECORD)
    result = _run(reconciled, ror_provider=ror, agent=_Agent("https://ror.org/invalid"))
    assert ror.calls == []
    assert result.memberships_created == 0
    assert any("not a ROR IRI" in w for w in result.warnings)


def test_org_stub_never_takes_its_iri_or_a_url_as_name() -> None:
    assert _build_org_stub({"ror_id": ROR}, source="t") is None
    assert _build_org_stub({"ror_id": ROR, "name": ""}, source="t") is None
    assert _build_org_stub({"ror_id": ROR, "name": ROR}, source="t") is None
    assert (
        _build_org_stub({"ror_id": ROR, "name": "http://example.org"}, source="t")
        is None
    )
    stub = _build_org_stub({"ror_id": ROR, "name": "EPFL (Switzerland)"}, source="t")
    assert stub is not None
    assert stub["schema:name"] == "EPFL"


def test_materialise_links_an_existing_organization_from_a_nameless_hit() -> None:
    reconciled = _reconciled(organizations=[{"id": ROR, "schema:name": "EPFL"}])
    counts = _materialise(
        reconciled=reconciled,
        person_id=PERSON,
        hits=[{"ror_id": ROR}],
        source="t",
        existing_org_ids={ROR},
        existing_membership_keys=set(),
    )
    assert counts == (1, 0)
    assert reconciled.entities["organizations"] == [{"id": ROR, "schema:name": "EPFL"}]


def test_materialise_adds_nothing_for_a_new_organization_without_a_name() -> None:
    reconciled = _reconciled()
    counts = _materialise(
        reconciled=reconciled,
        person_id=PERSON,
        hits=[{"ror_id": ROR, "name": ROR}],
        source="t",
        existing_org_ids=set(),
        existing_membership_keys=set(),
    )
    assert counts == (0, 0)
    assert not reconciled.entities.get("organizations")
    assert not reconciled.entities.get("memberships")


def test_rescue_without_an_organization_name_adds_nothing(monkeypatch) -> None:
    membership_id = f"{PERSON}__{ROR}"
    reconciled = ReconciledEntities(
        entities={
            "persons": [
                {
                    "id": PERSON,
                    "schema:name": "Alice",
                    "_dropped_affiliations": [
                        {
                            "membership_id": membership_id,
                            "org_id": ROR,
                            "org_name": None,
                        },
                    ],
                },
            ],
        },
    )
    monkeypatch.setattr(
        stage.RescueRefinerAgent,
        "run",
        AsyncMock(
            return_value=RescueRefinerOutput(
                decisions=[
                    RescueDecision(membership_id=membership_id, confidence=0.95),
                ],
            ),
        ),
    )
    warnings, stats = asyncio.run(
        stage._run_rescue_pass(
            reconciled=reconciled,
            gathered_context={
                "repository": {"full_name": "epfl/project", "readme_content": "EPFL"},
            },
        ),
    )
    assert stats["rescued"] == 0
    assert not reconciled.entities.get("organizations")
    assert not reconciled.memberships
    assert any("its organization has no name" in w for w in warnings)
