"""Per-triple provenance survives the steps that pass a triple along.

A later step that re-emits a triple keeps its origin (activity, evidence kind,
retrievals) and is recorded apart, under `gme:transformedBy`. Steps that
decide something record their reason and confidence, and the per-entity
refiners may give a one-line rationale, stored as `gme:reason`.
"""

from __future__ import annotations

# Boundary stubs keep production signatures; local imports keep each test's
# integration explicit.
# ruff: noqa: ARG001, ARG002, PLC0415, PLR2004
import asyncio
import json
from copy import deepcopy

import pytest

from git_metadata_extractor.observation.query_log import QueryLog, query_log_var
from git_metadata_extractor.providers.detection.github_url_classifier import (
    classify_github_url,
)

PERSON = "https://github.com/ada"
ORCID = "0000-0002-1825-0097"
ROR = "https://ror.org/02s376052"
ORG = ROR


@pytest.fixture
def trace():
    log = QueryLog(run_id="lineage-test", extract_full_path="https://github.com/acme/tool")
    token = query_log_var.set(log)
    yield log.evidence
    query_log_var.reset(token)


def _nodes(document):
    return {node["@id"]: node for node in document["@graph"]}


def _statement(nodes, subject, predicate):
    return next(
        n for n in nodes.values()
        if n.get("rdf:subject") == {"@id": subject}
        and n.get("rdf:predicate") == {"@id": predicate}
    )


def _ids(value):
    return [item["@id"] for item in value or []]


def _run_stages(graph, *stages):
    from git_metadata_extractor.pipeline.runner import Stage, run_pipeline
    from git_metadata_extractor.pipeline.state import PipelineState

    state = PipelineState(
        run_id="lineage-test",
        classification=classify_github_url("https://github.com/acme/tool", probe_accounts=False),
        runtime="hybrid",
        providers=None,
        payload={"@graph": graph},
    )
    asyncio.run(run_pipeline(state, [Stage(name=name, run=run) for name, run in stages]))
    return state.payload["@graph"]


def _activity_named(nodes, name):
    return next(
        identifier for identifier, node in nodes.items()
        if node.get("@type") == "prov:Activity"
        and str(node.get("schema:name", "")).endswith(name)
    )


# --- 1. a re-emitted triple keeps its origin ------------------------------------


def test_reemitted_triples_keep_their_lookup_and_evidence_kind(trace):
    """ORCID employment copied into a membership, then rewritten twice."""
    from git_metadata_extractor.agents.models import AgentResult, ProviderSet
    from git_metadata_extractor.agents.retry import with_retry

    class Orcid:
        def get_person_by_orcid(self, orcid):
            return {
                "orcid": orcid,
                "name": "Ada Lovelace",
                "employments": [{
                    "organization": "EPFL", "ror": "02s376052",
                    "role": "Research Software Engineer", "start_date": "2019-03-01",
                }],
            }

    async def person_agent(context, providers):
        record = providers.orcid.get_person_by_orcid(ORCID)
        employment = record["employments"][0]
        person = {
            "id": PERSON, "type": "schema:Person", "schema:name": record["name"],
            "pulse:orcidIdentifier": "https://orcid.org/" + ORCID,
        }
        membership = {
            "id": f"{PERSON}__EPFL", "type": "org:Membership",
            "identifiers": {"uuid": "membership-uuid"},
            "org:organization": ROR,
            "org:role": employment["role"],
            "time:hasBeginning": employment["start_date"] + "T00:00:00Z",
        }
        # The membership comes beside `data`, as the membership agent returns it.
        return AgentResult(data=person, stats={"memberships": [membership]})

    result = asyncio.run(with_retry(
        person_agent,
        providers=ProviderSet(github=object(), orcid=Orcid()),
        context={"agent_runtime": "rule_based"},
    ))
    graph = [deepcopy(result.data), deepcopy(result.stats["memberships"][0])]
    final_id = f"{PERSON}__{ROR}"

    def reconciliation(state):
        person, membership = state.payload["@graph"]
        membership["id"] = final_id  # the composite id now names the ROR
        person["org:hasMembership"] = [final_id]

    def canonical_projection(state):
        person, membership = state.payload["@graph"]
        person["pulse:orcidIdentifier"] = ORCID  # bare
        membership["time:hasBeginning"] = membership["time:hasBeginning"][:10]
        for entity in (person, membership):
            entity["@type"] = entity.pop("type")  # as the JSON-LD output has it

    graph = _run_stages(
        graph, ("reconciliation", reconciliation), ("canonical_projection", canonical_projection),
    )
    nodes = _nodes(trace.document(graph))
    lookup = next(i for i, n in nodes.items() if n.get("gme:service") == "orcid.get_person_by_orcid")
    agent = _activity_named(nodes, "person_agent")
    reconcile = _activity_named(nodes, "reconciliation")
    project = _activity_named(nodes, "canonical_projection")

    for subject, predicate, step in [
        (final_id, "org:role", reconcile),
        (final_id, "org:organization", reconcile),
        (final_id, "time:hasBeginning", project),
        (PERSON, "pulse:orcidIdentifier", project),
    ]:
        statement = _statement(nodes, subject, predicate)
        assert statement["prov:wasGeneratedBy"] == {"@id": agent}, predicate
        assert statement["gme:evidenceKind"] == "rule_based", predicate
        assert lookup in _ids(statement.get("gme:matchingQuery")), predicate
        assert step in _ids(statement.get("gme:transformedBy")), predicate

    # The link reconciliation added came with the membership.
    link = _statement(nodes, PERSON, "org:hasMembership")
    assert link["prov:wasGeneratedBy"] == {"@id": agent}
    assert reconcile in _ids(link["gme:transformedBy"])
    # Types get a statement too, after the entity's properties.
    typed = _statement(nodes, final_id, "rdf:type")
    assert typed["rdf:object"] == {"@id": "org:Membership"}
    assert typed["prov:wasGeneratedBy"] == {"@id": agent}


def test_new_values_of_a_step_stay_with_that_step(trace):
    """Inheriting is for values the step passed along, not for ones it added."""
    from git_metadata_extractor.observation.evidence import activity

    person = {"id": PERSON, "type": "schema:Person", "schema:name": "Ada"}
    with activity("person_agent", kind="rule_based"):
        trace.observe(person)

    def enrich(state):
        state.payload["@graph"][0]["schema:description"] = "Research software engineer"

    graph = _run_stages([deepcopy(person)], ("enrich", enrich))
    nodes = _nodes(trace.document(graph))
    description = _statement(nodes, PERSON, "schema:description")
    assert nodes[description["prov:wasGeneratedBy"]["@id"]]["schema:name"] == "enrich"
    assert description["gme:evidenceKind"] == "transformation"
    assert "gme:transformedBy" not in description


# --- 2. reasons and confidence ------------------------------------------------


def test_decision_records_reason_and_confidence_for_what_it_adds(trace):
    from git_metadata_extractor.observation.evidence import Decision, activity

    org = {"id": ORG, "type": "org:Organization", "schema:name": "EPFL"}
    with activity("organization_agent", kind="rule_based"):
        trace.observe(org)
    with activity("org_resolver", kind="refiner", entity_id=ORG):
        with activity("org_resolver_llm", kind="model", entity_id=ORG):
            pass  # the model call; its answer is applied below
        decided = Decision(lambda: [org], reason="Name and city match the ROR record", confidence=0.9)
        org["pulse:ror"] = ROR
        decided.record()
        # Until `record`, what a decision adds is not attributed.
        Decision(lambda: [org], reason="unused")
        org["schema:alternateName"] = "École polytechnique fédérale de Lausanne"
    nodes = _nodes(trace.document([org]))
    model = _activity_named(nodes, "org_resolver_llm")
    ror = _statement(nodes, ORG, "pulse:ror")
    assert ror["prov:wasGeneratedBy"] == {"@id": model}
    assert ror["gme:evidenceKind"] == "model"
    assert ror["gme:reason"] == "Name and city match the ROR record"
    assert ror["gme:confidence"] == 0.9
    name = _statement(nodes, ORG, "schema:name")
    assert name["gme:evidenceKind"] == "rule_based"
    assert "gme:reason" not in name
    assert _statement(nodes, ORG, "schema:alternateName")["gme:evidenceKind"] == "unattributed"


def test_rescued_membership_carries_the_model_reason_and_confidence(trace, monkeypatch):
    from git_metadata_extractor.agents.llm.refiners.rescue.agent import (
        RescueDecision,
        RescueRefinerOutput,
    )
    from git_metadata_extractor.observation.evidence import activity
    from git_metadata_extractor.pipeline.stages import refine_with_llm as stage
    from git_metadata_extractor.pipeline.stages.models import ReconciledEntities
    from git_metadata_extractor.pipeline.stages.refine_with_llm import (
        _graph,
        _run_rescue_pass,
    )

    org_id = "https://github.com/example-lab"
    membership_id = f"{PERSON}__{org_id}"
    reconciled = ReconciledEntities(entities={"persons": [{
        "id": PERSON, "type": "schema:Person", "schema:name": "Ada",
        "_dropped_affiliations": [{"membership_id": membership_id,
                                   "org_id": org_id, "org_name": "Example Lab"}],
    }]})

    async def run(self, *, refiner_input):
        with activity("rescue_llm", kind="model"):
            return RescueRefinerOutput(decisions=[RescueDecision(
                membership_id=membership_id, confidence=0.95,
                reason="The README thanks Example Lab for hosting the work.",
            )])

    monkeypatch.setattr(stage.RescueRefinerAgent, "run", run)
    _, stats = asyncio.run(_run_rescue_pass(
        reconciled=reconciled,
        gathered_context={"repository": {"full_name": "example-lab/project",
                                         "readme_content": "Example Lab"}},
    ))
    assert stats["rescued"] == 1
    nodes = _nodes(trace.document(_graph(reconciled)))
    model = _activity_named(nodes, "rescue_llm")
    for subject, predicate in [
        (membership_id, "org:organization"),
        (org_id, "schema:name"),
        (PERSON, "org:hasMembership"),  # the link takes the membership's reason
    ]:
        statement = _statement(nodes, subject, predicate)
        assert statement["prov:wasGeneratedBy"] == {"@id": model}, predicate
        assert statement["gme:evidenceKind"] == "model", predicate
        assert statement["gme:reason"].startswith("The README thanks Example Lab"), predicate
        assert statement["gme:confidence"] == 0.95, predicate
    # What was there before the rescue is not the model's.
    assert _statement(nodes, PERSON, "schema:name")["gme:evidenceKind"] != "model"


def test_bio_resolver_membership_carries_the_model_reason_and_confidence(trace):
    from git_metadata_extractor.agents.llm.refiners.bio_resolver import BioResolverPatch
    from git_metadata_extractor.observation.evidence import activity
    from git_metadata_extractor.pipeline.stages.models import ReconciledEntities
    from git_metadata_extractor.pipeline.stages.resolve_bio_to_ror_llm import (
        run_resolve_bio_to_ror_llm_stage,
    )

    class Agent:
        async def run(self, *, refiner_input, tools=None):
            with activity("bio_resolver_llm", kind="model"):
                return BioResolverPatch(
                    pulse_ror=ROR, reason="The bio says research engineer at EPFL.",
                    confidence=0.92,
                )

    class Ror:
        async def search(self, *args, **kwargs):
            return []

        def get_organization(self, ror_id):
            return {"id": ror_id, "name": "EPFL", "types": ["education"]}

    reconciled = ReconciledEntities(entities={"persons": [
        {"id": PERSON, "type": "schema:Person", "_bio": "Research engineer at EPFL"},
    ]})
    result = asyncio.run(run_resolve_bio_to_ror_llm_stage(
        reconciled=reconciled, provider=Ror(), agent=Agent(), max_concurrency=1,
        ror_provider=Ror(),
    ))
    assert result.memberships_created == 1
    nodes = _nodes(trace.document([reconciled.entities, reconciled.memberships]))
    model = _activity_named(nodes, "bio_resolver_llm")
    membership = f"{PERSON}__{ROR}"
    for subject, predicate in [(membership, "org:organization"), (ROR, "schema:name")]:
        statement = _statement(nodes, subject, predicate)
        assert statement["prov:wasGeneratedBy"] == {"@id": model}, predicate
        assert statement["gme:evidenceKind"] == "model", predicate
        assert statement["gme:reason"] == "The bio says research engineer at EPFL.", predicate
        assert statement["gme:confidence"] == 0.92, predicate


# --- 3. the refiners' rationale -----------------------------------------------


@pytest.mark.parametrize(
    "patch_type",
    [
        "membership.agent.MembershipRefinerPatch",
        "organization.agent.OrganizationRefinerPatch",
        "person.agent.PersonRefinerPatch",
        "repository.agent.RepositoryRefinerPatch",
    ],
)
def test_refiner_answers_validate_with_and_without_rationale(patch_type):
    import importlib

    from git_metadata_extractor.agents.llm.refiners.rationale import RATIONALE_MAX_CHARS

    module, name = patch_type.rsplit(".", 1)
    model = getattr(
        importlib.import_module(f"git_metadata_extractor.agents.llm.refiners.{module}"), name,
    )
    assert model.model_validate({}).rationale is None
    assert model.model_validate({"rationale": "  Named in the README. "}).rationale == (
        "Named in the README."
    )
    # A malformed rationale is dropped or cut, never a reason to retry.
    assert model.model_validate({"rationale": 42}).rationale is None
    assert len(model.model_validate({"rationale": "why " * 200}).rationale) == RATIONALE_MAX_CHARS
    assert "rationale" in model.model_json_schema()["properties"]
    assert "rationale" not in model.model_json_schema().get("required", [])


@pytest.mark.parametrize(
    ("provider", "model_name"),
    [
        ("openai-compatible", "openai/gpt-oss-120b"),  # forced answer tool
        ("openai-compatible", "Qwen/Qwen4-35B-A3B"),  # answer tool, not forced
        ("anthropic", "claude-sonnet-4-5"),  # prompted JSON text
    ],
)
@pytest.mark.parametrize("rationale", [None, "EPFL is a public research university."])
def test_refiner_rationale_becomes_the_reason_of_its_statements(
    trace, monkeypatch, provider, model_name, rationale,
):
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import FunctionModel

    import git_metadata_extractor.agents.llm.runtime as runtime_module
    from git_metadata_extractor.agents.llm.refiners.organization.agent import (
        OrganizationRefinerAgent,
        OrganizationRefinerInput,
    )
    from git_metadata_extractor.observation.evidence import activity
    from git_metadata_extractor.pipeline.stages.refine_with_llm import (
        ORG_PATCHABLE_FIELDS,
        _apply_patch,
        _run_refiner_safely,
    )

    answer_modes = []

    def respond(messages, info):
        answer = {"pulse:OrganizationType": "pulse:University"}
        if rationale is not None:
            answer["rationale"] = rationale
        answer_modes.append("tool" if info.output_tools else "text")
        if info.output_tools:
            return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, answer)])
        return ModelResponse(parts=[TextPart(json.dumps(answer))])

    monkeypatch.setattr(
        runtime_module.V2LLMRuntime, "_resolve_model_config",
        lambda _self: {"model": model_name, "provider": provider},
    )
    monkeypatch.setattr(runtime_module, "create_pydantic_ai_model", lambda _: FunctionModel(respond))
    monkeypatch.setattr(runtime_module, "get_model_parameters", lambda _: {})

    org = {
        "id": ORG, "type": "org:Organization", "schema:name": "EPFL",
        "pulse:OrganizationType": "pulse:OtherOrganizationType",
    }
    with activity("organization_agent", kind="rule_based"):
        trace.observe(org)
    _, patch, warnings = asyncio.run(_run_refiner_safely(
        coro=OrganizationRefinerAgent().run(refiner_input=OrganizationRefinerInput(entity=deepcopy(org))),
        entity=org, type_label="organization",
    ))
    assert warnings == []
    assert answer_modes == (["text"] if provider == "anthropic" else ["tool"])
    assert patch == {"pulse:OrganizationType": "pulse:University"}  # the rationale is not a field
    _, merge_warnings = _apply_patch(
        entity=org, patch=patch, whitelist=ORG_PATCHABLE_FIELDS, type_label="organization",
    )
    assert merge_warnings == []

    def canonical_projection(state):
        entity = state.payload["@graph"][0]
        entity["pulse:organizationType"] = [entity.pop("pulse:OrganizationType").lower()]

    graph = _run_stages([org], ("canonical_projection", canonical_projection))
    nodes = _nodes(trace.document(graph))
    statement = _statement(nodes, ORG, "pulse:organizationType")
    origin = nodes[statement["prov:wasGeneratedBy"]["@id"]]
    assert statement["gme:evidenceKind"] == "model"
    assert origin["gme:model"] == model_name
    assert _activity_named(nodes, "canonical_projection") in _ids(statement["gme:transformedBy"])
    if rationale is None:
        assert "gme:reason" not in statement
    else:
        assert statement["gme:reason"] == rationale
    assert _statement(nodes, ORG, "schema:name")["gme:evidenceKind"] == "rule_based"
