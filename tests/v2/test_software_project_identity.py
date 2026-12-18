"""Only a GitHub-only organization can be a pulse:SoftwareProject.

In BIOP/ijp-kheops the organization refiner typed the placeholder for
'PTBIOP' a software project ("the BIOP ImageJ/Fiji plugin update site").
The org resolver then gave it its Infoscience identity, the BioImaging and
Optics Core Facility (unit of EPFL), and the membership guard dropped Romain
Guiet's and Nicolas Chiaruttini's memberships in it. A ROR or Infoscience
identity makes an organization an institution or a unit of one: the type is
refused when a model proposes it, undone when the identity arrives later,
and ignored by both membership stages.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from typing import Any

import pytest

from git_metadata_extractor.agents.llm.refiners.org_resolver import OrgResolverPatch
from git_metadata_extractor.pipeline.stages import refine_with_llm
from git_metadata_extractor.pipeline.stages.models import (
    AssembledOutput,
    ReconciledEntities,
)
from git_metadata_extractor.pipeline.stages.refine_with_llm import (
    ORG_PATCHABLE_FIELDS,
    _apply_org_resolver_patch,
    _apply_refinement_results,
    _run_org_resolver_pass,
)
from git_metadata_extractor.pipeline.stages.software_project_memberships import (
    TYPE_BEFORE_SOFTWARE_PROJECT,
    drop_reconciled_software_project_memberships,
    drop_software_project_memberships,
    has_registered_identity,
    is_software_project,
)

BIOP_UUID = "939e45d9-7ba7-4f08-83c5-9f131eea32d1"
BIOP_UNIT = f"https://infoscience.epfl.ch/entities/orgunit/{BIOP_UUID}"
BIOP_NAME = "BioImaging and Optics Core Facility (PT-BIOP)"
PLACEHOLDER = "a81d3d85-be2e-4f7b-b2ef-f64f647c17a2"
EPFL = "https://ror.org/02s376052"
GUIET = "https://github.com/romainGuiet"
CHIARUTTINI = "https://orcid.org/0000-0003-4722-6245"
SOFTWARE_PROJECT = "pulse:SoftwareProject"


def _placeholder(org_type: str | None = None) -> dict[str, Any]:
    """'PTBIOP' as the GitHub profile company left it: no identity yet."""
    org: dict[str, Any] = {
        "id": PLACEHOLDER,
        "type": "org:Organization",
        "idSource": "uuid",
        "identifiers": {"uuid": PLACEHOLDER},
        "schema:name": "PTBIOP",
    }
    if org_type is not None:
        org["pulse:OrganizationType"] = org_type
    return org


def _resolver_patch(**fields: Any) -> OrgResolverPatch:
    return OrgResolverPatch(
        **{
            "pulse:infoscienceOrganizationIdentifier": BIOP_UNIT,
            "org:unitOf": EPFL,
            "schema:name_canonical": BIOP_NAME,
            "reason": "Infoscience DuckDB exact acronym match: acronym='PTBIOP'",
            "confidence": 0.95,
            **fields,
        },
    )


def _biop_unit(org_type: str = SOFTWARE_PROJECT) -> dict[str, Any]:
    """The BIOP unit at the end of refinement: Infoscience identity, typed
    a software project by the organization refiner."""
    org = _placeholder(org_type)
    assert _apply_org_resolver_patch(org, _resolver_patch())
    org["pulse:OrganizationType"] = org_type
    return org


def _membership(person: str, org_id: str) -> dict[str, Any]:
    return {
        "id": f"{person}__{org_id}",
        "type": "org:Membership",
        "org:organization": org_id,
        "_person_ref": person,
    }


def _person(person: str, name: str, org_id: str) -> dict[str, Any]:
    return {
        "id": person,
        "type": "schema:Person",
        "schema:name": name,
        "org:hasMembership": [f"{person}__{org_id}"],
    }


@pytest.mark.parametrize(
    "org",
    [
        {"id": BIOP_UNIT},
        {"@id": EPFL},
        {"id": PLACEHOLDER, "schema:identifier": EPFL},
        {"id": PLACEHOLDER, "identifiers": {"pulse:ror": EPFL}},
        {
            "id": PLACEHOLDER,
            "identifiers": {"pulse:infoscienceOrganizationIdentifier": BIOP_UUID},
        },
        {"id": PLACEHOLDER, "pulse:infoscienceOrganizationIdentifier": BIOP_UNIT},
    ],
)
def test_ror_and_infoscience_identities_are_registered(org: dict[str, Any]) -> None:
    assert has_registered_identity(org)
    assert not is_software_project({**org, "pulse:OrganizationType": SOFTWARE_PROJECT})


@pytest.mark.parametrize(
    "org",
    [
        {"id": "https://github.com/metatensor"},
        {
            "id": "https://github.com/metatensor",
            "pulse:githubOrganizationHandle": "https://github.com/metatensor",
            "identifiers": {
                "pulse:ror": None,
                "pulse:infoscienceOrganizationIdentifier": None,
            },
        },
        {"id": PLACEHOLDER, "identifiers": {"uuid": PLACEHOLDER}},
    ],
)
def test_github_only_organizations_can_be_software_projects(
    org: dict[str, Any],
) -> None:
    assert not has_registered_identity(org)
    assert is_software_project({**org, "pulse:OrganizationType": SOFTWARE_PROJECT})


def test_the_refiner_cannot_type_an_infoscience_unit_a_software_project() -> None:
    unit = _biop_unit("pulse:ResearchInstitution")
    warnings, by_type = _apply_refinement_results(
        [("organization", ORG_PATCHABLE_FIELDS)],
        [(unit, {"pulse:OrganizationType": SOFTWARE_PROJECT}, [])],
        SimpleNamespace(extended_enabled=True),
    )
    assert unit["pulse:OrganizationType"] == "pulse:ResearchInstitution"
    assert by_type["organization"] == {"refined": 0, "skipped": 1, "failed": 0}
    assert warnings == [
        (
            "refine_with_llm: dropped organization type rewrite ('BioImaging and Optics Core "
            "Facility (PT-BIOP)': current=pulse:ResearchInstitution → "
            "proposed=pulse:SoftwareProject) — an organization with a ROR or Infoscience "
            "identity is not a pulse:SoftwareProject"
        ),
    ]


def test_the_refiner_types_a_placeholder_and_remembers_its_type() -> None:
    org = _placeholder("pulse:ResearchInstitution")
    warnings, _ = _apply_refinement_results(
        [("organization", ORG_PATCHABLE_FIELDS)],
        [(org, {"pulse:OrganizationType": SOFTWARE_PROJECT}, [])],
        SimpleNamespace(extended_enabled=True),
    )
    assert warnings == []
    assert org["pulse:OrganizationType"] == SOFTWARE_PROJECT
    assert org[TYPE_BEFORE_SOFTWARE_PROJECT] == "pulse:ResearchInstitution"


class _Agent:
    def __init__(self, patch: OrgResolverPatch) -> None:
        self.patch = patch

    async def run(self, **_: Any) -> OrgResolverPatch:
        return self.patch


def _resolve(
    monkeypatch: pytest.MonkeyPatch,
    org: dict[str, Any],
    patch: OrgResolverPatch,
) -> tuple[dict[str, Any], list[str]]:
    """Run the org resolver pass on ``org``; the resolved organization and
    the warnings."""

    async def evidence(*_: Any, **__: Any) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(refine_with_llm, "OrgResolverAgent", lambda: _Agent(patch))
    monkeypatch.setattr(refine_with_llm, "_gather_federated_evidence", evidence)
    reconciled = ReconciledEntities(entities={"organizations": [org], "persons": []})
    warnings, stats = asyncio.run(
        _run_org_resolver_pass(
            reconciled=reconciled,
            gathered_context=None,
            providers=SimpleNamespace(ror_rag=object()),
        ),
    )
    assert stats["resolved"] == 1
    return reconciled.entities["organizations"][0], warnings


@pytest.mark.parametrize(
    ("before", "after"),
    [("pulse:ResearchInstitution", "pulse:ResearchInstitution"), (None, None)],
)
def test_the_org_resolver_undoes_the_type_with_the_infoscience_identity(
    monkeypatch: pytest.MonkeyPatch,
    before: str | None,
    after: str | None,
) -> None:
    # The refiner typed the placeholder first (accepted: it had no identity).
    org = _placeholder(before)
    _apply_refinement_results(
        [("organization", ORG_PATCHABLE_FIELDS)],
        [(org, {"pulse:OrganizationType": SOFTWARE_PROJECT}, [])],
        SimpleNamespace(extended_enabled=True),
    )
    assert org["pulse:OrganizationType"] == SOFTWARE_PROJECT

    org, warnings = _resolve(monkeypatch, org, _resolver_patch())

    assert org.get("pulse:OrganizationType") == after
    assert TYPE_BEFORE_SOFTWARE_PROJECT not in org
    assert has_registered_identity(org)
    kept = f"kept its type {after}" if after else "left it untyped"
    assert (
        f"org_resolver: {PLACEHOLDER} ({BIOP_NAME!r}) has a ROR or Infoscience identity, "
        f"so it is not a pulse:SoftwareProject; {kept}"
    ) in warnings


def test_the_org_resolver_cannot_type_what_it_identifies_a_software_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org, _ = _resolve(
        monkeypatch,
        _placeholder("pulse:ResearchInstitution"),
        _resolver_patch(**{"pulse:OrganizationType": SOFTWARE_PROJECT}),
    )
    assert org["pulse:OrganizationType"] == "pulse:ResearchInstitution"


def test_the_org_resolver_keeps_a_github_only_software_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org = _placeholder("pulse:ResearchInstitution")
    patch = OrgResolverPatch(
        **{
            "pulse:githubOrganizationHandle": "metatensor",
            "pulse:OrganizationType": SOFTWARE_PROJECT,
            "confidence": 0.9,
        },
    )
    org, _ = _resolve(monkeypatch, org, patch)
    assert org["pulse:OrganizationType"] == SOFTWARE_PROJECT
    assert is_software_project(org)


def _reconciled(unit: dict[str, Any]) -> ReconciledEntities:
    org_id = unit["id"]
    guiet = _membership(GUIET, org_id)
    chiaruttini = _membership(CHIARUTTINI, org_id)
    return ReconciledEntities(
        entities={
            "persons": [
                _person(GUIET, "Romain Guiet", org_id),
                _person(CHIARUTTINI, "Nicolas Chiaruttini", org_id),
            ],
            "organizations": [unit],
            "memberships": [dict(chiaruttini)],
        },
        memberships=[guiet, chiaruttini],
    )


@pytest.mark.parametrize(
    ("remembered", "after"),
    [("pulse:ResearchInstitution", "pulse:ResearchInstitution"), (None, None)],
)
def test_the_reconciled_stage_keeps_the_biop_memberships(
    remembered: str | None,
    after: str | None,
) -> None:
    unit = _biop_unit()
    if remembered:
        unit[TYPE_BEFORE_SOFTWARE_PROJECT] = remembered
    reconciled = _reconciled(unit)
    memberships = deepcopy(reconciled.memberships)

    warnings = drop_reconciled_software_project_memberships(reconciled)

    [unit] = reconciled.entities["organizations"]
    assert reconciled.memberships == memberships
    assert [m["_person_ref"] for m in reconciled.entities["memberships"]] == [
        CHIARUTTINI,
    ]
    assert [p["org:hasMembership"] for p in reconciled.entities["persons"]] == [
        [f"{GUIET}__{PLACEHOLDER}"],
        [f"{CHIARUTTINI}__{PLACEHOLDER}"],
    ]
    assert unit.get("pulse:OrganizationType") == after
    assert TYPE_BEFORE_SOFTWARE_PROJECT not in unit
    [warning] = warnings
    assert warning.startswith(
        f"software_project_memberships: {PLACEHOLDER} ({BIOP_NAME!r}) has a ROR or "
        "Infoscience identity, so it is not a pulse:SoftwareProject",
    )


def test_the_guard_keeps_the_biop_memberships() -> None:
    unit = {
        "id": BIOP_UNIT,
        "type": "org:Organization",
        "schema:name": BIOP_NAME,
        "org:unitOf": [EPFL],
        "pulse:OrganizationType": SOFTWARE_PROJECT,
    }
    assembled = AssembledOutput(
        root_entity={
            "id": "https://github.com/BIOP/ijp-kheops",
            "type": "schema:SoftwareSourceCode",
        },
        related_entities=[
            _person(GUIET, "Romain Guiet", BIOP_UNIT),
            _person(CHIARUTTINI, "Nicolas Chiaruttini", BIOP_UNIT),
            unit,
            _membership(GUIET, BIOP_UNIT),
            _membership(CHIARUTTINI, BIOP_UNIT),
        ],
    )
    before = deepcopy(assembled.related_entities)

    result, warnings = drop_software_project_memberships(assembled)

    memberships = [e for e in result.related_entities if e["type"] == "org:Membership"]
    assert [m["_person_ref"] for m in memberships] == [GUIET, CHIARUTTINI]
    persons = [e for e in result.related_entities if e["type"] == "schema:Person"]
    assert [p["org:hasMembership"] for p in persons] == [
        [f"{GUIET}__{BIOP_UNIT}"],
        [f"{CHIARUTTINI}__{BIOP_UNIT}"],
    ]
    [organization] = [
        e for e in result.related_entities if e["type"] == "org:Organization"
    ]
    assert "pulse:OrganizationType" not in organization
    assert warnings == [
        (
            f"software_project_memberships_guard: {BIOP_UNIT} ({BIOP_NAME!r}) has a ROR or "
            "Infoscience identity, so it is not a pulse:SoftwareProject; left it untyped"
        ),
    ]
    # The input is not mutated.
    assert assembled.related_entities == before
