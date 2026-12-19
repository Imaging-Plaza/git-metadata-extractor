"""Statements whose value no lookup returned literally still reach their source.

Three ways a step states a value it read without repeating it: it rewrites a
single-valued property (a model trimming a role), it maps a registry label
onto an ontology term (ROR `education` → `pulse:University`), or it drops the
`@` a profile writes before a handle. Each statement keeps the lookup it read.
"""

from __future__ import annotations

import json

# Boundary stubs keep production signatures.
# ruff: noqa: ARG002
import pytest

from git_metadata_extractor.observation.evidence import activity, observe_provider
from git_metadata_extractor.observation.query_log import QueryLog, query_log_var

ROR = "https://ror.org/02s376052"
OTHER_ROR = "https://ror.org/05a28rw58"
PERSON = "https://github.com/ada"
MEMBERSHIP = f"{PERSON}__{ROR}"
PROFILE = "urn:pulse:org-profile:github:cuspai"


@pytest.fixture
def trace():
    log = QueryLog(run_id="rewrites-test", extract_full_path="https://github.com/acme/tool")
    token = query_log_var.set(log)
    yield log.evidence
    query_log_var.reset(token)


class Orcid:
    def get_employments(self, orcid):
        return [{"organization": "EPFL", "role": "Invited Assistant, Section of Physics"}]


class Ror:
    def get_organization(self, ror_id):
        return {"id": ror_id, "name": "EPFL", "types": ["education", "funder"]}


class GitHub:
    def get_user(self, login):
        return {"login": login, "name": "Ada", "company": "@CuspAI"}


class GitHubProfiles:
    def get_user(self, login):
        return {"login": login, "html_url": f"https://github.com/{login}"}


def _statement(document, subject, predicate):
    return next(
        node
        for node in document["@graph"]
        if node.get("rdf:subject") == {"@id": subject}
        and node.get("rdf:predicate") == {"@id": predicate}
    )


def _sources(statement):
    return [
        item["@id"]
        for key in ("prov:wasDerivedFrom", "gme:matchingQuery")
        for item in statement.get(key, [])
    ]


def _service(document, service):
    return [n["@id"] for n in document["@graph"] if n.get("gme:service") == service]


def _membership(role):
    return {"id": MEMBERSHIP, "type": "org:Membership", "org:role": role}


def test_a_rewritten_role_is_derived_from_the_lookup_of_the_role_it_replaced(trace):
    with activity("PersonAgentV2.run", kind="rule_based"):
        employment = observe_provider(Orcid(), "orcid").get_employments("0000-0002-1825-0097")
        trace.observe(_membership(employment[0]["role"]))
    with activity("person_refiner", kind="model"):
        trace.observe(_membership("Invited Assistant"))

    document = trace.document([_membership("Invited Assistant")])
    statement = _statement(document, MEMBERSHIP, "org:role")
    assert statement["gme:evidenceKind"] == "model"
    assert _sources(statement) == _service(document, "orcid.get_employments")


def test_a_second_value_of_a_multi_valued_property_borrows_no_source(trace):
    person = {"id": PERSON, "type": "schema:Person"}
    with activity("PersonAgentV2.run", kind="rule_based"):
        user = observe_provider(GitHub(), "github").get_user("ada")
        trace.observe({**person, "schema:name": user["name"]})
    with activity("person_refiner", kind="model"):
        trace.observe({**person, "schema:name": "Ada Lovelace"})

    document = trace.document([{**person, "schema:name": "Ada Lovelace"}])
    assert _sources(_statement(document, PERSON, "schema:name")) == []


def test_a_property_single_valued_on_another_class_borrows_no_source(trace):
    """`schema:author` is single-valued on a contribution, not on an article:
    a second author is an addition, not a rewrite of the first."""
    article = {"id": "https://doi.org/10.1234/abc", "type": "schema:ScholarlyArticle"}
    with activity("ArticleAgent.run", kind="rule_based"):
        observe_provider(GitHubProfiles(), "github").get_user("ada")
        trace.observe({**article, "schema:author": [{"id": PERSON}]})
    authors = [{"id": PERSON}, {"id": "https://github.com/bob"}]
    with activity("discovery_refiner", kind="model"):
        trace.observe({**article, "schema:author": authors})

    document = trace.document([{**article, "schema:author": authors}])
    added = next(
        node
        for node in document["@graph"]
        if node.get("rdf:subject") == {"@id": article["id"]}
        and "github.com/bob" in json.dumps(node.get("rdf:object"))
    )
    first = next(
        node
        for node in document["@graph"]
        if node.get("rdf:subject") == {"@id": article["id"]}
        and PERSON in json.dumps(node.get("rdf:object"))
    )
    assert _sources(first) == _service(document, "github.get_user")
    assert added["gme:evidenceKind"] == "model"
    assert _sources(added) == []


def test_an_organization_type_cites_the_registry_record_of_that_organization(trace):
    ror = observe_provider(Ror(), "ror")
    with activity("OrganizationAgentV2.run", kind="model"):
        ror.get_organization(ROR)
        ror.get_organization(OTHER_ROR)
        org = {"id": ROR, "type": "org:Organization", "pulse:organizationType": "pulse:University"}
        trace.observe(org)

    document = trace.document([org])
    lookups = _sources(_statement(document, ROR, "pulse:organizationType"))
    own = [
        n["@id"]
        for n in document["@graph"]
        if n.get("gme:service") == "ror.get_organization"
        and n["gme:arguments"]["@value"] == {"ror_id": ROR}
    ]
    assert lookups == own


def test_an_organization_type_the_record_does_not_state_cites_nothing(trace):
    with activity("OrganizationAgentV2.run", kind="model"):
        observe_provider(Ror(), "ror").get_organization(ROR)
        org = {"id": ROR, "type": "org:Organization", "pulse:organizationType": "pulse:PrivateCompany"}
        trace.observe(org)

    document = trace.document([org])
    assert _sources(_statement(document, ROR, "pulse:organizationType")) == []


def test_a_handle_cites_the_profile_that_wrote_it_with_an_at_sign(trace):
    with activity("resolve_company_to_ror", kind="model"):
        observe_provider(GitHub(), "github").get_user("ada")
        profile = {
            "id": PROFILE,
            "type": "pulse:OrganizationProfile",
            "pulse:organizationHandle": "CuspAI",
        }
        trace.observe(profile)

    document = trace.document([profile])
    statement = _statement(document, PROFILE, "pulse:organizationHandle")
    assert _sources(statement) == _service(document, "github.get_user")
