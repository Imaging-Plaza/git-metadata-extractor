"""Nobody is a member of an organization typed pulse:SoftwareProject.

Memberships in software projects (metatensor, MDAnalysis, Open Journals,
[C]Worthy, spylang) are dropped at the end of the reconciled chain, and a
guard late in the assembled chain drops any that remain, with a warning.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from git_metadata_extractor.pipeline.run import ASSEMBLED_CHAIN, RECONCILED_CHAIN
from git_metadata_extractor.pipeline.stages import infer_article_source_organization
from git_metadata_extractor.pipeline.stages.models import (
    AssembledOutput,
    ReconciledEntities,
)
from git_metadata_extractor.pipeline.stages.software_project_memberships import (
    drop_reconciled_software_project_memberships,
    drop_software_project_memberships,
    is_software_project,
)

PERSON = "https://github.com/alice"
PROJECT = "https://github.com/metatensor"
EPFL = "https://ror.org/02s376052"


def _org(org_id: str, name: str, org_type: Any) -> dict[str, Any]:
    return {
        "id": org_id,
        "type": "org:Organization",
        "schema:name": name,
        "pulse:OrganizationType": org_type,
    }


def _membership(
    org_id: str,
    *,
    mid: str | None = None,
    **fields: Any,
) -> dict[str, Any]:
    return {
        "id": mid or f"{PERSON}__{org_id}",
        "type": "org:Membership",
        "org:organization": org_id,
        "_person_ref": PERSON,
        **fields,
    }


def _person(*refs: str) -> dict[str, Any]:
    return {
        "id": PERSON,
        "type": "schema:Person",
        "schema:name": "Alice",
        "org:hasMembership": list(refs),
    }


@pytest.mark.parametrize(
    "org",
    [
        {"pulse:OrganizationType": "pulse:SoftwareProject"},
        {"pulse:OrganizationType": "pulse:softwareproject"},
        {"pulse:organizationType": ["pulse:University", "pulse:SoftwareProject"]},
        {"pulse:organizationType": [{"@id": "pulse:SoftwareProject"}]},
    ],
)
def test_software_project_types_are_recognised(org: dict[str, Any]) -> None:
    assert is_software_project(org)


@pytest.mark.parametrize(
    "org",
    [
        {},
        {"pulse:OrganizationType": None},
        {"pulse:OrganizationType": "pulse:University"},
        None,
        "x",
    ],
)
def test_other_organizations_are_not_software_projects(org: Any) -> None:
    assert not is_software_project(org)


def _reconciled() -> ReconciledEntities:
    project_membership = _membership(PROJECT)
    epfl_membership = _membership(EPFL)
    return ReconciledEntities(
        entities={
            "persons": [_person(project_membership["id"], epfl_membership["id"])],
            "organizations": [
                _org(PROJECT, "metatensor", "pulse:SoftwareProject"),
                _org(EPFL, "EPFL", "pulse:University"),
            ],
            "memberships": [dict(project_membership)],
        },
        memberships=[project_membership, epfl_membership],
    )


def test_reconciled_memberships_in_software_projects_are_dropped() -> None:
    reconciled = _reconciled()
    warnings = drop_reconciled_software_project_memberships(reconciled)
    assert [m["org:organization"] for m in reconciled.memberships] == [EPFL]
    assert reconciled.entities["memberships"] == []
    assert reconciled.entities["persons"][0]["org:hasMembership"] == [
        f"{PERSON}__{EPFL}",
    ]
    # The organization itself stays.
    assert {o["id"] for o in reconciled.entities["organizations"]} == {PROJECT, EPFL}
    assert warnings == [
        (
            f"software_project_memberships: dropped Membership '{PERSON}__{PROJECT}' — "
            f"{PROJECT} ('metatensor') is a pulse:SoftwareProject; people contribute to a "
            "software project, they are not its members"
        ),
    ]


def test_nothing_changes_without_software_projects() -> None:
    reconciled = _reconciled()
    reconciled.entities["organizations"][0]["pulse:OrganizationType"] = (
        "pulse:CommunitySpace"
    )
    before = (
        list(reconciled.memberships),
        list(reconciled.entities["persons"][0]["org:hasMembership"]),
    )
    assert drop_reconciled_software_project_memberships(reconciled) == []
    assert (
        reconciled.memberships,
        reconciled.entities["persons"][0]["org:hasMembership"],
    ) == before


def test_a_membership_moved_off_the_project_keeps_its_reference() -> None:
    # Its composite id still names the project, but it is now in EPFL.
    moved = _membership(EPFL, mid=f"{PERSON}__{PROJECT}")
    reconciled = ReconciledEntities(
        entities={
            "persons": [_person(moved["id"], f"{PERSON}__{PROJECT}__2020-01-01")],
            "organizations": [_org(PROJECT, "metatensor", "pulse:SoftwareProject")],
        },
        memberships=[moved],
    )
    assert drop_reconciled_software_project_memberships(reconciled) == []
    assert reconciled.memberships == [moved]
    # A reference without a membership body is read by its composite id.
    assert reconciled.entities["persons"][0]["org:hasMembership"] == [moved["id"]]


def _assembled(
    *memberships: dict[str, Any],
    extra: list[dict[str, Any]] | None = None,
) -> AssembledOutput:
    return AssembledOutput(
        root_entity={
            "id": "https://github.com/metatensor/metatensor",
            "type": "schema:SoftwareSourceCode",
        },
        related_entities=[
            _person(*(m["id"] for m in memberships)),
            _org(PROJECT, "metatensor", "pulse:SoftwareProject"),
            _org(EPFL, "EPFL", "pulse:University"),
            *memberships,
            *(extra or []),
        ],
    )


def test_guard_drops_assembled_memberships_with_a_warning() -> None:
    assembled = _assembled(_membership(PROJECT), _membership(EPFL))
    before = deepcopy(assembled.related_entities)
    result, warnings = drop_software_project_memberships(assembled)
    by_type: dict[str, list[dict[str, Any]]] = {}
    for entity in result.related_entities:
        by_type.setdefault(entity["type"], []).append(entity)
    assert [m["org:organization"] for m in by_type["org:Membership"]] == [EPFL]
    assert by_type["schema:Person"][0]["org:hasMembership"] == [f"{PERSON}__{EPFL}"]
    assert {o["id"] for o in by_type["org:Organization"]} == {PROJECT, EPFL}
    assert len(warnings) == 1
    assert warnings[0].startswith(
        "software_project_memberships_guard: dropped Membership",
    )
    # The input is not mutated.
    assert assembled.related_entities == before


def test_guard_is_a_no_op_without_such_memberships() -> None:
    assembled = _assembled(_membership(EPFL))
    result, warnings = drop_software_project_memberships(assembled)
    assert result is assembled
    assert warnings == []


def test_guard_keeps_a_software_project_from_becoming_a_source_organization() -> None:
    article = {
        "id": "https://doi.org/10.1/x",
        "type": "schema:ScholarlyArticle",
        "schema:datePublished": "2024-05-01",
        "schema:author": [PERSON],
    }
    dated = {"time:hasBeginning": "2023-01-01", "time:hasEnd": None}
    assembled = _assembled(_membership(PROJECT, **dated), extra=[article])
    unguarded, _ = infer_article_source_organization(assembled)
    [stamped] = [e for e in unguarded.related_entities if e["id"] == article["id"]]
    assert (
        stamped.get("schema:sourceOrganization") == PROJECT
    )  # what the guard prevents

    guarded, _ = drop_software_project_memberships(assembled)
    inferred, _ = infer_article_source_organization(guarded)
    [kept] = [e for e in inferred.related_entities if e["id"] == article["id"]]
    assert not kept.get("schema:sourceOrganization")


def test_stages_sit_after_every_producer() -> None:
    reconciled_names = [stage.name for stage in RECONCILED_CHAIN]
    assert reconciled_names[-1] == "software_project_memberships"
    names = [stage.name for stage in ASSEMBLED_CHAIN]
    guard = names.index("software_project_memberships_guard")
    for earlier in (
        "prune_dangling_refs",
        "github_handle_parents",
        "org_relationships",
        "org_unit_inference",
        "demote_github_props_to_units",
        "fork_parent_stubs",
    ):
        assert names.index(earlier) < guard, earlier
    assert guard < names.index("article_source_org_inference")
