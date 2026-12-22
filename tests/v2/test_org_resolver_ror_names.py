"""An organization that takes a ROR record as its identity takes its name.

In BIOP/ijp-kheops the org resolver gave Curtis Rueden's self-declared
company 'Eliceiri/LOCI lab, UW-Madison' the ROR id of the University of
Wisconsin-Madison, and the organization kept the lab's name. The name now
comes from the ROR hit the resolver saw, else from the ROR record; without
either the ROR id is not given. The placeholder resolver likewise only
rewrites a placeholder into a ROR organization with the record's name.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from git_metadata_extractor.agents.llm.refiners.org_resolver import OrgResolverPatch
from git_metadata_extractor.pipeline.stages import (
    refine_with_llm,
    resolve_placeholder_orgs_to_ror,
)
from git_metadata_extractor.pipeline.stages.models import ReconciledEntities
from git_metadata_extractor.pipeline.stages.refine_with_llm import (
    _run_org_resolver_pass,
)
from git_metadata_extractor.pipeline.stages.resolve_placeholder_orgs_to_ror import (
    run_resolve_placeholder_orgs_to_ror_stage,
)

PLACEHOLDER = "cc9e5d0a-6e3a-4775-aef3-bd4475f2dd2b"
LAB = "Eliceiri/LOCI lab, UW-Madison"
UW_MADISON = "https://ror.org/01y2jtd41"
UW_MADISON_NAME = "University of Wisconsin–Madison"  # noqa: RUF001 - the record's en dash
REASON = 'ROR hit: "Name: University of Wisconsin–Madison ... Aliases: UW–Madison"'  # noqa: RUF001


def _placeholder() -> dict[str, Any]:
    return {
        "id": PLACEHOLDER,
        "type": "org:Organization",
        "idSource": "uuid",
        "identifiers": {"uuid": PLACEHOLDER, "pulse:ror": None},
        "schema:name": LAB,
        "pulse:OrganizationType": "pulse:ResearchInstitution",
    }


def _patch(**fields: Any) -> OrgResolverPatch:
    return OrgResolverPatch(
        **{"pulse:ror": UW_MADISON, "reason": REASON, "confidence": 0.75, **fields},
    )


class _Agent:
    def __init__(self, patch: OrgResolverPatch) -> None:
        self.patch = patch

    async def run(self, **_: Any) -> OrgResolverPatch:
        return self.patch


class _Ror:
    """`ror.get_organization`: one record, or an error."""

    def __init__(self, record: dict[str, Any] | Exception) -> None:
        self.record = record
        self.calls: list[str] = []

    def get_organization(self, ror_id: str) -> dict[str, Any]:
        self.calls.append(ror_id)
        if isinstance(self.record, Exception):
            raise self.record
        return self.record


def _resolve(
    monkeypatch: pytest.MonkeyPatch,
    patch: OrgResolverPatch,
    *,
    pre_fetched: dict[str, Any] | None = None,
    ror: _Ror | None = None,
) -> tuple[dict[str, Any], list[str], dict[str, int]]:
    """Run the org resolver pass on the lab; the organization, the
    warnings and the counts."""

    async def evidence(*_: Any, **__: Any) -> dict[str, Any]:
        return dict(pre_fetched or {})

    monkeypatch.setattr(refine_with_llm, "OrgResolverAgent", lambda: _Agent(patch))
    monkeypatch.setattr(refine_with_llm, "_gather_federated_evidence", evidence)
    reconciled = ReconciledEntities(
        entities={"organizations": [_placeholder()], "persons": []},
    )
    providers = SimpleNamespace(ror_rag=object(), ror=ror)
    warnings, stats = asyncio.run(
        _run_org_resolver_pass(
            reconciled=reconciled,
            gathered_context=None,
            providers=providers,
        ),
    )
    [org] = reconciled.entities["organizations"]
    return org, warnings, stats


def _assert_uw_madison(org: dict[str, Any]) -> None:
    assert org["schema:name"] == UW_MADISON_NAME
    assert org["schema:identifier"] == UW_MADISON
    assert org["identifiers"]["pulse:ror"] == UW_MADISON
    # The lab's name stays as an internal breadcrumb only.
    assert org["_original_name"] == LAB


def test_the_lab_takes_the_name_of_the_ror_hit_it_was_resolved_with(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ror = _Ror({"id": UW_MADISON, "name": "not used"})
    pre_fetched = {
        "ror_hits_for_unit": [
            {"name": "Eliceiri Lab (United States)", "id": "https://ror.org/05abcdefg"},
        ],
        "ror_hits_for_parent": [
            {
                "name": f"{UW_MADISON_NAME} (United States)",
                "id": UW_MADISON,
                "country": "US",
            },
        ],
    }
    org, warnings, stats = _resolve(
        monkeypatch,
        _patch(),
        pre_fetched=pre_fetched,
        ror=ror,
    )

    _assert_uw_madison(org)
    assert ror.calls == []
    assert stats["resolved"] == 1
    assert (
        f"org_resolver: renamed {LAB!r} to {UW_MADISON_NAME!r}, the name of its ROR "
        f"record {UW_MADISON}"
    ) in warnings


def test_without_a_hit_the_name_comes_from_the_ror_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ror = _Ror({"id": UW_MADISON, "name": UW_MADISON_NAME, "types": ["education"]})
    # A hit from another index whose id merely ends like a ROR id is not it.
    pre_fetched = {
        "federated_indices": [
            {
                "index": "github",
                "id": "https://github.com/01y2jtd41",
                "name": "Impostor",
            },
        ],
    }
    org, _, _ = _resolve(monkeypatch, _patch(), pre_fetched=pre_fetched, ror=ror)

    _assert_uw_madison(org)
    assert ror.calls == [UW_MADISON]


def test_the_models_name_does_not_override_the_ror_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ror = _Ror({"id": UW_MADISON, "name": UW_MADISON_NAME})
    org, _, _ = _resolve(
        monkeypatch,
        _patch(**{"schema:name_canonical": "Eliceiri/LOCI Lab"}),
        ror=ror,
    )
    _assert_uw_madison(org)


@pytest.mark.parametrize(
    "ror",
    [
        None,
        _Ror(RuntimeError("ROR API down")),
        _Ror({"id": "https://ror.org/02s376052", "name": "EPFL"}),
        _Ror({"id": UW_MADISON, "name": ""}),
        _Ror({"id": UW_MADISON, "name": UW_MADISON}),
    ],
)
def test_without_the_ror_name_the_ror_id_is_not_given(
    monkeypatch: pytest.MonkeyPatch,
    ror: _Ror | None,
) -> None:
    org, warnings, stats = _resolve(monkeypatch, _patch(), ror=ror)

    assert org["schema:name"] == LAB
    assert not org["identifiers"].get("pulse:ror")
    assert "schema:identifier" not in org
    assert stats["declined"] == 1
    assert (
        f"org_resolver: {UW_MADISON} not given to {LAB!r} — no ROR record name to name it with"
    ) in warnings


def test_the_rest_of_the_patch_still_applies_without_the_ror_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org, _, stats = _resolve(
        monkeypatch,
        _patch(**{"pulse:githubOrganizationHandle": "uw-loci"}),
    )
    assert stats["resolved"] == 1
    assert org["schema:name"] == LAB
    assert org["pulse:githubOrganizationHandle"] == "https://github.com/uw-loci"
    assert not org["identifiers"].get("pulse:ror")


def test_the_placeholder_resolver_needs_the_ror_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def nameless_hit(*_: Any, **__: Any) -> tuple[dict[str, Any], str]:
        return {"ror_id": UW_MADISON, "name": "", "types": ["education"]}, "accepted"

    monkeypatch.setattr(resolve_placeholder_orgs_to_ror, "_resolve_one", nameless_hit)
    reconciled = ReconciledEntities(
        entities={"organizations": [_placeholder()], "persons": []},
    )
    result = asyncio.run(
        run_resolve_placeholder_orgs_to_ror_stage(
            reconciled=reconciled,
            provider=object(),
        ),
    )
    [org] = reconciled.entities["organizations"]
    assert result.placeholders_resolved == 0
    assert result.rejection_reasons == {"no_ror_name": 1}
    assert org["id"] == PLACEHOLDER
    assert org["schema:name"] == LAB
