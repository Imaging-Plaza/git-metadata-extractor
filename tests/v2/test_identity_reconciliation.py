from copy import deepcopy
from itertools import permutations

import pytest

from git_metadata_extractor.pipeline.stages import reconciliation


ORCID = "https://orcid.org/0000-0002-1825-0097"
UUID = "11111111-1111-4111-8111-111111111111"


def test_late_person_identity_preserves_memberships_contributions_and_source_facts():
    github = "https://github.com/alice"
    org = "https://ror.org/02hdt9m26"
    repo = "https://github.com/alice/project"
    entities = {
        "persons": [
            {"id": github, "idSource": "pulse:githubUsername",
             "identifiers": {"pulse:githubUsername": "alice", "uuid": UUID},
             "_source_facts": {"github": {"schema:name": "Alice"}},
             "org:hasMembership": [github + "__" + org],
             "pulse:hasContribution": [github + "__" + repo]},
            {"id": ORCID, "idSource": "pulse:orcid",
             "identifiers": {"pulse:orcid": ORCID, "pulse:githubUsername": "ALICE"},
             "_source_facts": {"orcid": {"schema:name": "Alice Smith"}}},
        ],
        "organizations": [],
        "repositories": [{"id": repo, "schema:author": [{"@id": github}]}],
        "memberships": [{"id": github + "__" + org, "_person_ref": github,
                         "org:organization": org, "org:role": "Researcher",
                         "identifiers": {"uuid": UUID, "pulse:composite": github + "__" + org}}],
        "contributions": [{"id": github + "__" + repo, "schema:author": github,
                           "pulse:contributionTo": repo, "pulse:contributionCount": 7}],
    }
    reconciliation.reconcile_entity_identities(entities)
    assert len(entities["persons"]) == 1
    person = entities["persons"][0]
    assert person["id"] == ORCID
    assert person["identifiers"]["uuid"] == UUID
    assert set(person["_source_facts"]) == {"github", "orcid"}
    assert entities["repositories"][0]["schema:author"] == [{"@id": ORCID}]
    assert entities["memberships"][0]["id"] == ORCID + "__" + org
    assert entities["memberships"][0]["identifiers"]["uuid"] == UUID
    assert entities["contributions"][0]["schema:author"] == ORCID
    assert person["org:hasMembership"] == [ORCID + "__" + org]
    before = deepcopy(entities)
    reconciliation.reconcile_entity_identities(entities)
    assert entities == before


def test_napari_late_org_identity_keeps_distinct_membership_roles_and_dates():
    github = "https://github.com/napari"
    entities = {
        "organizations": [
            {"id": github, "idSource": "pulse:githubOrganizationHandle",
             "pulse:githubOrganizationHandle": github, "identifiers": {"uuid": UUID}},
            {"id": "old-org", "idSource": "uuid", "pulse:githubOrganizationHandle": "napari",
             "identifiers": {"uuid": "22222222-2222-4222-8222-222222222222"}},
        ],
        "memberships": [
            {"id": "alice__old-org", "_person_ref": "alice", "org:organization": "old-org",
             "org:role": "Developer", "time:hasBeginning": "2020-01-01"},
            {"id": "bob__old-org", "_person_ref": "bob", "org:organization": "old-org",
             "org:role": "Maintainer", "time:hasBeginning": "2021-01-01"},
        ],
    }
    reconciliation.reconcile_entity_identities(entities)
    assert len(entities["organizations"]) == 1
    assert [m["org:organization"] for m in entities["memberships"]] == [github, github]
    assert [m["org:role"] for m in entities["memberships"]] == ["Developer", "Maintainer"]
    assert [m["time:hasBeginning"] for m in entities["memberships"]] == ["2020-01-01", "2021-01-01"]


def test_shared_handle_does_not_merge_conflicting_authoritative_identities():
    entities = {"organizations": [
        {"identifiers": {"pulse:ror": ror, "pulse:githubOrganizationHandle": "shared"}}
        for ror in ("https://ror.org/02hdt9m26", "https://ror.org/021nxhr62")
    ], "persons": [
        {"identifiers": {"pulse:orcid": orcid, "pulse:githubUsername": "shared"}}
        for orcid in (ORCID, "https://orcid.org/0000-0003-4875-9422")
    ]}
    reconciliation.reconcile_entity_identities(entities)
    assert len(entities["persons"]) == len(entities["organizations"]) == 2


def test_enriched_person_id_promotes_and_remaps_previous_id():
    github = "https://github.com/alice"
    entities = {"persons": [{"id": github, "idSource": "pulse:githubUsername",
                            "identifiers": {"pulse:githubUsername": "alice", "pulse:orcid": ORCID,
                                            "uuid": UUID}}],
                "contributions": [{"id": github + "__repo", "schema:author": github}]}
    reconciliation.reconcile_entity_identities(entities)
    assert entities["persons"][0]["id"] == ORCID
    assert entities["contributions"][0]["schema:author"] == ORCID


def test_initial_reconciliation_preserves_old_identity_links_and_conflicting_rors():
    entities = {
        "persons": [{"id": UUID, "idSource": "uuid", "identifiers": {
            "uuid": UUID, "pulse:orcid": ORCID, "pulse:githubUsername": "alice"}}],
        "organizations": [{"identifiers": {"pulse:ror": ror,
                                            "pulse:githubOrganizationHandle": "shared"}}
                          for ror in ("https://ror.org/02hdt9m26", "https://ror.org/021nxhr62")],
        "repositories": [{"pulse:githubRepositoryHandle": "alice/project",
                          "schema:author": [UUID]}],
    }
    result = reconciliation.reconcile_entities(entities)
    assert result.entities["persons"][0]["id"] == ORCID
    assert result.entities["repositories"][0]["schema:author"] == [ORCID]
    assert len(result.entities["organizations"]) == 2


def test_assembled_napari_identity_projects_one_profile_with_consistent_inverse():
    from git_metadata_extractor.pipeline.stages.canonical_projection import project_canonical
    from git_metadata_extractor.pipeline.stages.jsonld_build import build_jsonld_output
    from git_metadata_extractor.pipeline.stages.models import AssembledOutput
    from git_metadata_extractor.schema import load_jsonld_context
    from git_metadata_extractor.validation.layers import Layer, validate_layer

    github = "https://github.com/napari"
    orgs = [{"id": identity, "type": "org:Organization", "schema:name": "napari",
             "pulse:githubOrganizationHandle": github, "identifiers": {"uuid": UUID}}
            for identity in (github, "old-org")]
    assembled = AssembledOutput(root_entity=orgs[0], related_entities=[orgs[1], {
        "id": "https://github.com/alice", "type": "schema:Person", "schema:name": "Alice",
        "pulse:githubUsername": "https://github.com/alice",
        "org:hasMembership": ["https://github.com/alice__old-org"],
    }, {
        "id": "https://github.com/alice__old-org", "type": "org:Membership",
        "org:organization": "old-org", "org:role": "Developer",
    }])
    reconciliation.reconcile_assembled_identities(assembled)
    document = build_jsonld_output(assembled=assembled, jsonld_context=load_jsonld_context())
    canonical = project_canonical(document["@graph"])
    org_nodes = [n for n in canonical["@graph"] if n["@type"] == "org:Organization"]
    profiles = [n for n in canonical["@graph"] if n["@type"] == "pulse:OrganizationProfile"]
    assert len(org_nodes) == len(profiles) == 1
    assert profiles[0]["pulse:organizationProfileOf"] == {"@id": github}
    membership = next(n for n in canonical["@graph"] if n["@type"] == "org:Membership")
    assert membership["org:organization"] == {"@id": github}
    result = validate_layer(canonical, Layer.CANONICAL)
    assert not result.skipped
    assert result.conforms, result.violations


def test_late_merge_folds_undated_memberships_of_one_pair_keeping_the_first_role():
    # The role is not part of a membership's identity (canonicalization.membership):
    # two undated records of one person in one organization are one membership.
    github = "https://github.com/napari"
    entities = {"organizations": [
        {"id": key, "pulse:githubOrganizationHandle": github} for key in (github, "old-org")
    ], "memberships": [
        {"id": "alice__" + key, "_person_ref": "alice", "org:organization": key,
         "org:role": role, "identifiers": {"uuid": identifier, "pulse:composite": "alice__" + key}}
        for key, role, identifier in (
            (github, "Developer", UUID),
            ("old-org", "Maintainer", "22222222-2222-4222-8222-222222222222"),
        )
    ]}
    reconciliation.reconcile_entity_identities(entities)
    [membership] = entities["memberships"]
    assert membership["id"] == "alice__" + github
    assert membership["org:role"] == "Developer"
    assert membership["_other_roles"] == ["Maintainer"]
    assert membership["org:organization"] == github


def test_reconciled_wrapper_preserves_both_edge_locations():
    from git_metadata_extractor.pipeline.stages.models import ReconciledEntities

    first = {"id": "alice__one", "org:role": "Developer"}
    second = {"id": "alice__two", "org:role": "Maintainer"}
    state = ReconciledEntities(entities={"memberships": [first]}, memberships=[second])
    reconciliation.reconcile_reconciled_identities(state)
    assert len(state.memberships) == 2
    assert state.entities["memberships"] == state.memberships


@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_explicit_identity_bridge_merges_complementary_people(order):
    people = [
        {"identifiers": {"pulse:githubUsername": "alice"}},
        {"identifiers": {"pulse:orcid": ORCID}},
        {"identifiers": {"pulse:orcid": ORCID, "pulse:githubUsername": "alice"}},
    ]
    entities = {"persons": [people[index] for index in order]}
    reconciliation.reconcile_entity_identities(entities)
    assert len(entities["persons"]) == 1
    assert entities["persons"][0]["id"] == ORCID


def test_sparse_identity_bridge_does_not_join_conflicting_orcids():
    entities = {"persons": [
        {"identifiers": {"pulse:githubUsername": "alice", "pulse:orcid": ORCID}},
        {"identifiers": {"pulse:githubUsername": "alice", "pulse:orcid": "0000-0003-4875-9422"}},
        {"identifiers": {"pulse:githubUsername": "alice"}},
    ]}
    reconciliation.reconcile_entity_identities(entities)
    assert len(entities["persons"]) == 3
