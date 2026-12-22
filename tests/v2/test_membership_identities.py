"""Stable membership IRIs.

A person's memberships in one organization with the same dates (none
included) are one membership, whatever their roles. Distinct ones get stable
ids instead of random UUIDs: the undated one is ``<person>__<org>``, a dated
one ``<person>__<org>__<hash of start|end>`` (`canonicalization.membership`).
The person's ``org:hasMembership`` points at every final id.
"""

from __future__ import annotations

import hashlib
from copy import deepcopy
from itertools import permutations
from typing import Any

import pytest

from git_metadata_extractor.canonicalization.membership import (
    membership_iri,
    membership_qualifier,
)
from git_metadata_extractor.pipeline.stages import reconciliation
from git_metadata_extractor.pipeline.stages.canonical_projection import (
    project_canonical,
)
from git_metadata_extractor.pipeline.stages.jsonld_build import build_jsonld_output
from git_metadata_extractor.pipeline.stages.models import (
    AssembledOutput,
    ReconciledEntities,
)
from git_metadata_extractor.schema import load_jsonld_context
from git_metadata_extractor.unify.remap import _remap_composite_id
from git_metadata_extractor.validation.layers import Layer, validate_layer

PERSON = "https://github.com/chiarutt"
ORCID = "https://orcid.org/0000-0002-1825-0097"
ORG = "https://ror.org/01swzsf04"
PLAIN = f"{PERSON}__{ORG}"
UUIDS = [f"{n}1111111-1111-4111-8111-111111111111" for n in range(1, 6)]


def _q(start: str, end: str) -> str:
    return membership_qualifier(start, end)


def _membership(  # noqa: PLR0913 - one keyword per membership field
    *,
    uid: str,
    mid: str = PLAIN,
    role: str | None = None,
    start: str | None = None,
    end: str | None = None,
    evidence: str | None = None,
) -> dict[str, Any]:
    return {
        "id": mid,
        "type": "org:Membership",
        "shacl": "pulse:MembershipShape",
        "identifiers": {"uuid": uid, "pulse:composite": PLAIN},
        "idSource": "pulse:composite",
        "org:organization": ORG,
        "org:role": role,
        "time:hasBeginning": start,
        "time:hasEnd": end,
        "_person_ref": PERSON,
        **({"_evidence": [{"source": evidence}]} if evidence else {}),
    }


def _entities(
    *memberships: dict[str, Any],
    refs: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "persons": [
            {
                "id": PERSON,
                "idSource": "pulse:githubUsername",
                "identifiers": {"pulse:githubUsername": "chiarutt"},
                "org:hasMembership": refs if refs is not None else [PLAIN],
            },
        ],
        "memberships": list(memberships),
    }


def _ids(entities: dict[str, Any]) -> list[str]:
    return [m["id"] for m in entities["memberships"]]


def test_identical_memberships_merge_into_one() -> None:
    entities = _entities(
        _membership(uid=UUIDS[0], evidence="github"),
        _membership(uid=UUIDS[1], mid=UUIDS[1], evidence="orcid"),
    )
    reconciliation.reconcile_entity_identities(entities)
    [membership] = entities["memberships"]
    assert membership["id"] == PLAIN
    assert membership["identifiers"]["uuid"] == UUIDS[0]
    assert membership["_evidence"] == [{"source": "github"}, {"source": "orcid"}]
    assert entities["persons"][0]["org:hasMembership"] == [PLAIN]


def test_equal_roles_merge_and_the_longer_spelling_wins() -> None:
    entities = _entities(
        _membership(uid=UUIDS[0], role="PhD Student", start="2011-02-01"),
        _membership(uid=UUIDS[1], role="Ph.D Student", start="2011-02-01"),
    )
    reconciliation.reconcile_entity_identities(entities)
    [membership] = entities["memberships"]
    assert membership["org:role"] == "Ph.D Student"


def test_undated_keeps_the_plain_id_and_the_dated_one_is_qualified_by_its_dates() -> (
    None
):
    # Chiaruttini in EPFL: one undated, one 2011-02-01..2018-07-31 (both were urn:pulse:<uuid>).
    entities = _entities(
        _membership(uid=UUIDS[0], start="2011-02-01", end="2018-07-31"),
        _membership(uid=UUIDS[1]),
    )
    reconciliation.reconcile_entity_identities(entities)
    dated = PLAIN + _q("2011-02-01", "2018-07-31")
    assert _ids(entities) == [PLAIN, dated]
    assert [m["time:hasBeginning"] for m in entities["memberships"]] == [
        None,
        "2011-02-01",
    ]
    for membership in entities["memberships"]:
        assert membership["idSource"] == "pulse:composite"
        assert membership["identifiers"]["pulse:composite"] == PLAIN
    # The person referenced only the plain id; it now has both.
    assert entities["persons"][0]["org:hasMembership"] == [PLAIN, dated]


def test_every_dated_membership_is_qualified_by_a_hash_of_its_dates() -> None:
    entities = _entities(
        _membership(uid=UUIDS[0], start="2019-10-15"),
        _membership(uid=UUIDS[1], start="2018-01-01", end="2025-01-01"),
    )
    reconciliation.reconcile_entity_identities(entities)
    assert _ids(entities) == [
        PLAIN + _q("2018-01-01", "2025-01-01"),
        PLAIN + _q("2019-10-15", ""),
    ]
    assert _q("2019-10-15", "") == "__" + hashlib.sha256(b"2019-10-15|").hexdigest()[:8]


def test_an_end_date_alone_qualifies_too() -> None:
    entities = _entities(_membership(uid=UUIDS[0]), _membership(uid=UUIDS[1], end="2020-12-31"))
    reconciliation.reconcile_entity_identities(entities)
    assert _ids(entities) == [PLAIN, PLAIN + _q("", "2020-12-31")]


def test_the_role_is_not_part_of_the_key() -> None:
    # An undated record with a role and one without are one membership.
    entities = _entities(
        _membership(uid=UUIDS[0]),
        _membership(uid=UUIDS[1], role="Chercheur Associé"),
    )
    reconciliation.reconcile_entity_identities(entities)
    [membership] = entities["memberships"]
    assert membership["id"] == PLAIN
    assert membership["org:role"] == "Chercheur Associé"


def test_different_roles_with_the_same_dates_keep_the_first_role() -> None:
    entities = _entities(
        _membership(uid=UUIDS[0], role="Developer", start="2020-01-01"),
        _membership(uid=UUIDS[1], role="Maintainer", start="2020-01-01"),
    )
    reconciliation.reconcile_entity_identities(entities)
    [membership] = entities["memberships"]
    assert membership["id"] == PLAIN + _q("2020-01-01", "")
    assert membership["org:role"] == "Developer"
    assert membership["_other_roles"] == ["Maintainer"]


def test_the_qualifier_depends_on_the_dates_only() -> None:
    a = membership_iri(PERSON, ORG, "2011-02-01", "2018-07-31")
    b = membership_iri(ORCID, "https://github.com/epfl", "2011-02-01", "2018-07-31")
    assert a.rsplit("__", 1)[1] == b.rsplit("__", 1)[1]
    assert membership_iri(PERSON, ORG) == PLAIN
    assert membership_iri(PERSON, ORG, " 2011-02-01 ") == membership_iri(PERSON, ORG, "2011-02-01")


@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_ids_do_not_depend_on_order_and_rerunning_changes_nothing(
    order: tuple[int, ...],
) -> None:
    records = [
        _membership(uid=UUIDS[0], role="Developer"),
        _membership(uid=UUIDS[1], start="2018-01-01", end="2025-01-01"),
        _membership(uid=UUIDS[2], start="2019-10-15"),
    ]
    entities = _entities(*(deepcopy(records[i]) for i in order))
    reconciliation.reconcile_entity_identities(entities)
    by_uuid = {m["identifiers"]["uuid"]: m["id"] for m in entities["memberships"]}
    assert by_uuid == {
        UUIDS[0]: PLAIN,
        UUIDS[1]: PLAIN + _q("2018-01-01", "2025-01-01"),
        UUIDS[2]: PLAIN + _q("2019-10-15", ""),
    }
    assert sorted(entities["persons"][0]["org:hasMembership"]) == sorted(
        by_uuid.values(),
    )
    before = deepcopy(entities)
    reconciliation.reconcile_entity_identities(entities)
    assert entities == before


def test_a_person_renamed_to_their_orcid_gets_every_final_id() -> None:
    entities = _entities(
        _membership(uid=UUIDS[0]),
        _membership(uid=UUIDS[1], mid=UUIDS[1], start="2011-02-01"),
    )
    entities["persons"].append(
        {
            "id": ORCID,
            "idSource": "pulse:orcid",
            "identifiers": {"pulse:orcid": ORCID, "pulse:githubUsername": "chiarutt"},
        },
    )
    reconciliation.reconcile_entity_identities(entities)
    [person] = entities["persons"]
    assert person["id"] == ORCID
    plain = f"{ORCID}__{ORG}"
    dated = plain + _q("2011-02-01", "")
    assert _ids(entities) == [plain, dated]
    assert person["org:hasMembership"] == [plain, dated]
    assert all(m["_person_ref"] == ORCID for m in entities["memberships"])


def test_reconciled_wrapper_keeps_both_memberships_referenced() -> None:
    dated = _membership(uid=UUIDS[0], start="2011-02-01", end="2018-07-31")
    undated = _membership(uid=UUIDS[1])
    reconciled = ReconciledEntities(
        entities={
            **_entities(undated),
            "organizations": [{"id": ORG, "identifiers": {"pulse:ror": ORG}}],
        },
        memberships=[dated],
    )
    reconciliation.reconcile_reconciled_identities(reconciled)
    expected = sorted([PLAIN, PLAIN + _q("2011-02-01", "2018-07-31")])
    assert sorted(m["id"] for m in reconciled.memberships) == expected
    assert reconciled.entities["memberships"] == reconciled.memberships
    assert sorted(reconciled.entities["persons"][0]["org:hasMembership"]) == expected


def test_two_dated_positions_survive_full_reconciliation() -> None:
    # A PhD and a later postdoc in one organization (ORCID): two memberships,
    # not one 2011-2022 span.
    phd = _membership(uid=UUIDS[0], role="PhD student", start="2011-02-01", end="2016-01-31")
    postdoc = _membership(uid=UUIDS[1], mid=UUIDS[1], role="Postdoc", start="2016-02-01", end="2022-01-31")
    entities = _entities(phd, postdoc)
    entities["organizations"] = [
        {"id": ORG, "idSource": "pulse:ror", "identifiers": {"pulse:ror": ORG}, "schema:name": "EPFL"},
    ]
    reconciled = reconciliation.reconcile_entities(entities)
    memberships = sorted(reconciled.memberships, key=lambda m: m["time:hasBeginning"])
    assert [m["id"] for m in memberships] == [
        PLAIN + _q("2011-02-01", "2016-01-31"),
        PLAIN + _q("2016-02-01", "2022-01-31"),
    ]
    assert [m["org:role"] for m in memberships] == ["PhD student", "Postdoc"]


def test_assembled_memberships_project_to_stable_iris_and_conform() -> None:
    org = "https://github.com/napari"
    person = "https://github.com/alice"
    plain = f"{person}__{org}"
    root = {
        "id": org,
        "type": "org:Organization",
        "schema:name": "napari",
        "pulse:githubOrganizationHandle": org,
        "identifiers": {"uuid": UUIDS[4]},
    }
    memberships = [
        {
            "id": UUIDS[n],
            "type": "org:Membership",
            "org:organization": org,
            "_person_ref": person,
            "org:role": role,
            "time:hasBeginning": start,
            "identifiers": {"uuid": UUIDS[n]},
        }
        for n, role, start in ((0, "Developer", None), (1, "Maintainer", "2021-01-01"))
    ]
    assembled = AssembledOutput(
        root_entity=root,
        related_entities=[
            {
                "id": person,
                "type": "schema:Person",
                "schema:name": "Alice",
                "pulse:githubUsername": person,
                "org:hasMembership": [UUIDS[0]],
            },
            *memberships,
        ],
    )
    reconciliation.reconcile_assembled_identities(assembled)
    document = build_jsonld_output(
        assembled=assembled,
        jsonld_context=load_jsonld_context(),
    )
    canonical = project_canonical(document["@graph"])
    nodes = canonical["@graph"]
    iris = sorted(n["@id"] for n in nodes if n["@type"] == "org:Membership")
    assert iris == [plain, plain + _q("2021-01-01", "")]
    [alice] = [n for n in nodes if n["@id"] == person]
    assert sorted(ref["@id"] for ref in alice["org:hasMembership"]) == iris
    result = validate_layer(canonical, Layer.CANONICAL)
    assert not result.skipped
    assert result.conforms, result.violations


def test_repointing_keeps_the_qualifier() -> None:
    old_org, new_org = "urn:test:unit", ORG
    plain = f"{PERSON}__{old_org}"
    q = _q("2011-02-01", "")
    reconciled = ReconciledEntities(
        entities={
            "persons": [
                {"id": PERSON, "org:hasMembership": [plain, plain + q]},
            ],
        },
        memberships=[
            {
                "id": plain,
                "org:organization": old_org,
                "_person_ref": PERSON,
                "identifiers": {},
            },
            {
                "id": plain + q,
                "org:organization": old_org,
                "_person_ref": PERSON,
                "time:hasBeginning": "2011-02-01",
                "identifiers": {},
            },
        ],
    )
    assert reconciliation.repoint_memberships(reconciled, {old_org: new_org}) == len(
        ["undated", "dated"],
    )
    assert [m["id"] for m in reconciled.memberships] == [PLAIN, PLAIN + q]
    assert reconciled.entities["persons"][0]["org:hasMembership"] == [PLAIN, PLAIN + q]


def test_store_side_remap_keeps_the_qualifier() -> None:
    mapping = {PERSON: ORCID, "https://github.com/epfl": ORG}
    assert (
        _remap_composite_id(f"{PERSON}__{ORG}__2011-02-01", mapping)
        == f"{ORCID}__{ORG}__2011-02-01"
    )
    assert (
        _remap_composite_id(f"{PERSON}__https://github.com/epfl__developer", mapping)
        == f"{ORCID}__{ORG}__developer"
    )
    assert _remap_composite_id(f"{PERSON}__{ORG}", mapping) == f"{ORCID}__{ORG}"
    # An endpoint that itself contains `__` is still remapped whole.
    repo = "https://github.com/acme/my__tool"
    assert _remap_composite_id(
        f"{PERSON}__{repo}",
        {repo: "https://github.com/acme/tool"},
    ) == (f"{PERSON}__https://github.com/acme/tool")
