"""An organization is never a unit of itself.

Found over the 100-repository corpus (2026-12-02): an Infoscience unit such as
"SDSC - Administration" came out as `org:unitOf` itself, because its parent's
acronym resolved through the shared organization lookup to the unit. The
self-reference also kept the unit alive through the orphan check.
"""

from __future__ import annotations

from git_metadata_extractor.pipeline.stages.models import AssembledOutput
from git_metadata_extractor.pipeline.stages.prune_dangling_refs import (
    prune_dangling_refs,
)
from git_metadata_extractor.pipeline.stages.reconciliation import (
    _prune_unresolved_organization_hierarchy_links,
    _register_lookup_token,
)

UNIT = (
    "https://infoscience.epfl.ch/entities/orgunit/6d7cce13-173e-4fb9-929d-96f16f77a10d"
)
PARENT = "https://ror.org/02hdt9m26"
PERSON = "https://github.com/alice"


def _org(org_id: str, name: str, **links: list[str]) -> dict:
    return {"id": org_id, "type": "org:Organization", "schema:name": name, **links}


def test_reconciliation_drops_a_parent_token_that_resolves_to_the_unit() -> None:
    unit = _org(
        UNIT,
        "SDSC - Administration",
        **{"org:unitOf": ["SDSC"], "org:hasUnit": ["SDSC"]},
    )
    parent = _org(PARENT, "Swiss Data Science Center")
    lookup: dict[str, str] = {}
    _register_lookup_token(lookup, UNIT, UNIT)
    _register_lookup_token(lookup, PARENT, PARENT)
    _register_lookup_token(lookup, "SDSC", UNIT)

    warnings = _prune_unresolved_organization_hierarchy_links(
        organizations=[unit, parent],
        organization_lookup=lookup,
    )

    assert unit["org:unitOf"] == []
    assert unit["org:hasUnit"] == []
    expected = (
        "Dropped unresolved organization hierarchy references during reconciliation: "
        "org:hasUnit=1, org:unitOf=1"
    )
    assert warnings == [expected]


def test_reconciliation_keeps_a_real_parent() -> None:
    unit = _org(UNIT, "SDSC - Administration", **{"org:unitOf": [PARENT]})
    parent = _org(PARENT, "Swiss Data Science Center", **{"org:hasUnit": [UNIT]})
    lookup: dict[str, str] = {}
    _register_lookup_token(lookup, UNIT, UNIT)
    _register_lookup_token(lookup, PARENT, PARENT)

    warnings = _prune_unresolved_organization_hierarchy_links(
        organizations=[unit, parent],
        organization_lookup=lookup,
    )

    assert unit["org:unitOf"] == [PARENT]
    assert parent["org:hasUnit"] == [UNIT]
    assert warnings == []


def test_pruning_removes_self_references_from_any_producer() -> None:
    membership = {
        "id": f"{PERSON}__{UNIT}",
        "type": "org:Membership",
        "org:organization": UNIT,
    }
    person = {
        "id": PERSON,
        "type": "schema:Person",
        "schema:name": "Alice",
        "org:hasMembership": [membership["id"]],
    }
    unit = _org(
        UNIT,
        "SDSC - Administration",
        **{"org:unitOf": [UNIT, PARENT], "org:hasUnit": [UNIT]},
    )
    parent = _org(PARENT, "Swiss Data Science Center", **{"org:hasUnit": [UNIT]})
    assembled = AssembledOutput(
        root_entity=person,
        related_entities=[membership, unit, parent],
        excluded_entities=[],
    )

    output, _warnings = prune_dangling_refs(assembled)

    by_id = {entity["id"]: entity for entity in output.related_entities}
    assert by_id[UNIT]["org:unitOf"] == [PARENT]
    assert by_id[UNIT]["org:hasUnit"] == []
    assert by_id[PARENT]["org:hasUnit"] == [UNIT]


def test_an_organization_referenced_only_by_itself_is_an_orphan() -> None:
    person = {"id": PERSON, "type": "schema:Person", "schema:name": "Alice"}
    loner = _org(UNIT, "SDSC - Administration", **{"org:unitOf": [UNIT]})
    assembled = AssembledOutput(
        root_entity=person,
        related_entities=[loner],
        excluded_entities=[],
    )

    output, warnings = prune_dangling_refs(assembled)

    assert output.related_entities == []
    assert any("dropped orphan Organization" in warning for warning in warnings)
