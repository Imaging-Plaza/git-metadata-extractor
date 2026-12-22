"""Statements that used to reach no retrieval now reach the lookups behind them.

One test per gap seen in a full run: links to memberships, rule-mapped
literals (organization types, platforms), Infoscience profiles and deposits,
the company-to-ROR stage, and model decisions (through the inputs of the
model call, `prov:used`).
"""

from __future__ import annotations

# Boundary stubs keep production signatures; local imports keep each test's
# integration explicit.
# ruff: noqa: ARG001, ARG002, PLC0415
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
PERSON_UUID = "c1d56d6a-60a0-4d20-87d8-3c9e2ed49291"
ORGUNIT_UUID = "939e45d9-7ba7-4f08-83c5-9f131eea32d1"
REPO = "https://github.com/acme/tool"


@pytest.fixture
def trace():
    log = QueryLog(run_id="gaps-test", extract_full_path=REPO)
    token = query_log_var.set(log)
    yield log.evidence
    query_log_var.reset(token)


def _nodes(document):
    return {node["@id"]: node for node in document["@graph"]}


def _statement(nodes, subject, predicate, value=None):
    return next(
        n
        for n in nodes.values()
        if n.get("rdf:subject") == {"@id": subject}
        and n.get("rdf:predicate") == {"@id": predicate}
        and (value is None or n.get("rdf:object") in (value, {"@id": value}))
    )


def _ids(value):
    return [item["@id"] for item in value or []]


def _lookups(statement):
    return _ids(statement.get("gme:matchingQuery")) + _ids(
        statement.get("prov:wasDerivedFrom"),
    )


def _service(nodes, service):
    return [i for i, n in nodes.items() if n.get("gme:service") == service]


def _run_stages(graph, *stages):
    from git_metadata_extractor.pipeline.runner import Stage, run_pipeline
    from git_metadata_extractor.pipeline.state import PipelineState

    state = PipelineState(
        run_id="gaps-test",
        classification=classify_github_url(REPO, probe_accounts=False),
        runtime="hybrid",
        providers=None,
        payload={"@graph": graph},
    )
    asyncio.run(
        run_pipeline(state, [Stage(name=name, run=run) for name, run in stages]),
    )
    return state.payload["@graph"]


def _agent(name, run, **providers):
    """Run `run(context, providers)` the way the orchestrator runs an agent."""
    from git_metadata_extractor.agents.models import ProviderSet
    from git_metadata_extractor.agents.retry import with_retry

    run.__qualname__ = name
    providers.setdefault("github", object())
    return asyncio.run(
        with_retry(
            run,
            providers=ProviderSet(**providers),
            context={"agent_runtime": "rule_based"},
        ),
    )


class Ror:
    def search_organizations(self, query):
        return [
            {"id": ROR, "name": "EPFL", "types": ["education"]},
            {
                "id": "https://ror.org/05a28rw58",
                "name": "ETH Zurich",
                "types": ["education"],
            },
        ]


# --- 1. a link to a membership carries what the membership rests on ------------


def test_link_to_a_membership_carries_its_lookups(trace):
    """MembershipAgentV2 makes the membership, reconciliation links the person."""
    from git_metadata_extractor.agents.models import ProviderSet
    from git_metadata_extractor.agents.retry import with_retry
    from git_metadata_extractor.agents.rule_based.membership_agent import (
        MembershipAgentV2,
    )

    class Orcid:
        def get_person_by_orcid(self, orcid):
            return {
                "orcid": orcid,
                "employments": [
                    {
                        "organization": "EPFL",
                        "ror": "02s376052",
                        "role": "Research Software Engineer",
                        "start_date": "2019-03-01",
                    },
                ],
            }

    async def person_agent(context, providers):
        record = providers.orcid.get_person_by_orcid(ORCID)
        return {
            "id": PERSON,
            "type": "schema:Person",
            "schema:name": "Ada",
            "affiliations": record["employments"],
        }

    person = _agent("PersonAgentV2.run", person_agent, orcid=Orcid()).data

    async def org_agent(context, providers):
        hit = providers.ror.search_organizations("EPFL")[0]
        return {"id": hit["id"], "type": "org:Organization", "schema:name": hit["name"]}

    org = _agent("OrganizationAgentV2.run", org_agent, ror=Ror()).data
    result = asyncio.run(
        with_retry(
            MembershipAgentV2(),
            providers=ProviderSet(github=object()),
            context={
                "agent_runtime": "rule_based",
                "persons": [person],
                "organizations": [org],
            },
        ),
    )
    membership = result.stats["memberships"][0]
    assert membership["org:organization"] == ROR

    def reconciliation(state):
        state.payload["@graph"][0]["org:hasMembership"] = [membership["id"]]

    graph = _run_stages(
        [
            {k: v for k, v in person.items() if k != "affiliations"},
            org,
            deepcopy(membership),
        ],
        ("reconciliation", reconciliation),
    )
    nodes = _nodes(trace.document(graph))
    orcid = _service(nodes, "orcid.get_person_by_orcid")[0]
    ror = _service(nodes, "ror.search_organizations")[0]
    assert set(_lookups(_statement(nodes, membership["id"], "org:organization"))) >= {
        orcid,
        ror,
    }
    link = _statement(nodes, PERSON, "org:hasMembership")
    assert (
        nodes[link["prov:wasGeneratedBy"]["@id"]]["schema:name"]
        == "MembershipAgentV2.run"
    )
    assert {orcid, ror} <= set(_ids(link["gme:matchingQuery"]))


# --- 2. a literal a rule computed from a record --------------------------------


def test_rule_mapped_organization_type_points_at_the_record(trace):
    async def org_agent(context, providers):
        hit = providers.ror.search_organizations("EPFL")[0]
        org_type = "pulse:University" if "education" in hit["types"] else None
        return {
            "id": hit["id"],
            "type": "org:Organization",
            "schema:name": hit["name"],
            "pulse:OrganizationType": org_type,
        }

    org = _agent("OrganizationAgentV2.run", org_agent, ror=Ror()).data
    unit = {"id": "https://github.com/epfl-lab", "type": "org:Organization"}

    def canonical_projection(state):
        entity = state.payload["@graph"][0]
        entity["pulse:organizationType"] = entity.pop("pulse:OrganizationType")
        # A link to another entity of the graph is not read off a record.
        entity["org:hasUnit"] = [unit["id"]]
        entity["@type"] = entity.pop("type")

    graph = _run_stages([org, unit], ("canonical_projection", canonical_projection))
    nodes = _nodes(trace.document(graph))
    ror = _service(nodes, "ror.search_organizations")[0]
    kind = _statement(nodes, ROR, "pulse:organizationType")
    assert kind["gme:evidenceKind"] == "rule_based"
    assert _lookups(kind) == [ror]
    assert "gme:matchingQuery" not in _statement(nodes, ROR, "org:hasUnit")
    assert "gme:matchingQuery" not in _statement(
        nodes,
        ROR,
        "rdf:type",
    )  # nor is a type


def test_platform_a_stage_adds_points_at_the_repository_record(trace):
    from git_metadata_extractor.observation.evidence import activity, observe_provider

    class GitHub:
        def get_repository(self, full_name):
            return {
                "full_name": full_name,
                "html_url": f"https://github.com/{full_name}",
                "license": {"spdx_id": "MIT"},
            }

    with activity("context_gather", kind="retrieval"):
        observe_provider(GitHub(), "github").get_repository("acme/tool")

    async def repo_agent(context, providers):
        return {
            "id": REPO,
            "type": "schema:SoftwareSourceCode",
            "schema:name": "tool",
            "schema:license": "https://spdx.org/licenses/MIT.html",
        }

    repo = _agent("RepositoryAgentV2.run", repo_agent).data

    def canonical_projection(state):
        state.payload["@graph"][0]["pulse:platform"] = "pulse:GitHub"

    def output_assembly(state):
        state.payload["@graph"][0]["schema:citation"] = ["https://doi.org/10.1/x"]
        state.payload["@graph"].append(
            {"id": "https://doi.org/10.1/x", "type": "schema:ScholarlyArticle"},
        )

    graph = _run_stages(
        [repo],
        ("canonical_projection", canonical_projection),
        ("output_assembly", output_assembly),
    )
    nodes = _nodes(trace.document(graph))
    record = _service(nodes, "github.get_repository")[0]
    platform = _statement(nodes, REPO, "pulse:platform")
    assert (
        nodes[platform["prov:wasGeneratedBy"]["@id"]]["schema:name"]
        == "canonical_projection"
    )
    assert _lookups(platform) == [record]
    assert _lookups(_statement(nodes, REPO, "schema:license")) == [record]
    assert "gme:matchingQuery" not in _statement(nodes, REPO, "schema:citation")


# --- 3. Infoscience records -----------------------------------------------------


def test_infoscience_identifiers_trace_profiles_and_org_units(trace):
    from git_metadata_extractor.canonicalization.infoscience import (
        infoscience_org_iri,
        infoscience_person_iri,
    )
    from git_metadata_extractor.pipeline.stages.canonical_projection import (
        _project_person,
    )

    class Infoscience:
        def search_person(self, query):
            return [
                {
                    "infosciencePersonIdentifier": PERSON_UUID,
                    "name": "Ada Lovelace",
                    "orcid": None,
                    "affiliations": [],
                    "profileUrl": "https://infoscience.epfl.ch/handle/20.500.14299/1",
                },
            ]

        def search_orgunit(self, query):
            return [
                {
                    "infoscienceOrgUnitIdentifier": ORGUNIT_UUID,
                    "name": "BIOP",
                    "parentOrganization": None,
                    "url": None,
                },
            ]

    async def person_agent(context, providers):
        match = providers.infoscience.search_person("Ada Lovelace")[0]
        return {
            "id": PERSON,
            "type": "schema:Person",
            "schema:name": match["name"],
            "pulse:infosciencePersonIdentifier": infoscience_person_iri(
                match["infosciencePersonIdentifier"],
            ),
            "schema:url": [match["profileUrl"]],
        }

    async def org_agent(context, providers):
        match = providers.infoscience.search_orgunit("BIOP")[0]
        iri = infoscience_org_iri(match["infoscienceOrgUnitIdentifier"])
        return {
            "id": iri,
            "type": "org:Organization",
            "schema:name": match["name"],
            "pulse:infoscienceOrganizationIdentifier": iri,
        }

    person = _agent("PersonAgentV2.run", person_agent, infoscience=Infoscience()).data
    org = _agent("OrganizationAgentV2.run", org_agent, infoscience=Infoscience()).data

    def canonical_projection(state):
        node = {
            "@id": PERSON,
            **{k: v for k, v in state.payload["@graph"][0].items() if k != "id"},
        }
        projected, profiles = _project_person(node)
        projected["id"] = projected.pop("@id")
        state.payload["@graph"][0] = projected
        state.payload["@graph"].extend({"id": p.pop("@id"), **p} for p in profiles)

    graph = _run_stages([person, org], ("canonical_projection", canonical_projection))
    profile = f"urn:pulse:profile:infoscience:{PERSON_UUID}"
    assert any(node.get("id") == profile for node in graph)
    nodes = _nodes(trace.document(graph))
    search = _service(nodes, "infoscience.search_person")[0]
    assert f"https://infoscience.epfl.ch/entities/person/{PERSON_UUID}" in _ids(
        nodes[search]["gme:source"],
    )
    for subject, predicate in [
        (profile, "pulse:platform"),
        (profile, "pulse:platformUsername"),
        (profile, "rdf:type"),
        (PERSON, "pulse:hasProfile"),
    ]:
        assert search in _lookups(_statement(nodes, subject, predicate)), predicate
    orgunit = _service(nodes, "infoscience.search_orgunit")[0]
    org_iri = infoscience_org_iri(ORGUNIT_UUID)
    assert orgunit in _lookups(
        _statement(nodes, org_iri, "pulse:infoscienceOrganizationIdentifier"),
    )


# --- 4. the company-to-ROR stage -------------------------------------------------


def test_company_memberships_point_at_the_profile_and_the_resolving_lookup(trace):
    from git_metadata_extractor.observation.evidence import observe_provider
    from git_metadata_extractor.pipeline.stages.models import ReconciledEntities
    from git_metadata_extractor.pipeline.stages.resolve_company_to_ror import (
        run_resolve_company_to_ror_stage,
    )

    class GitHub:
        def get_user(self, login):
            if login == "ada":
                return {"login": "ada", "html_url": PERSON, "company": "@AcmeLab, EPFL"}
            return {
                "login": "AcmeLab",
                "html_url": "https://github.com/AcmeLab",
                "type": "Organization",
                "name": "Acme Lab",
            }

    class RorRag:
        async def search(self, query, scope_mode, top_k, rerank):
            return [
                {
                    "ror_id": ROR,
                    "name": "EPFL (Switzerland)",
                    "types": ["education"],
                    "score": 0.9,
                    "snippet": "Acronyms: EPFL",
                },
                {
                    "ror_id": "https://ror.org/05a28rw58",
                    "name": "ETH Zurich",
                    "types": ["education"],
                    "score": 0.6,
                },
            ]

    async def person_agent(context, providers):
        user = providers.github.get_user("ada")
        return {
            "id": PERSON,
            "type": "schema:Person",
            "schema:name": "Ada",
            "pulse:githubUsername": user["html_url"],
            "_company": user["company"],
        }

    person = _agent("PersonAgentV2.run", person_agent, github=GitHub()).data
    reconciled = ReconciledEntities(entities={"persons": [deepcopy(person)]})

    async def resolve_company_to_ror(state):
        await run_resolve_company_to_ror_stage(
            reconciled=reconciled,
            provider=observe_provider(RorRag(), "ror_rag"),
            github_provider=observe_provider(GitHub(), "github"),
        )
        state.payload["@graph"] = [reconciled.entities]

    graph = _run_stages([person], ("resolve_company_to_ror", resolve_company_to_ror))
    nodes = _nodes(trace.document(graph))
    profile_lookup, org_lookup = _service(nodes, "github.get_user")
    ror_lookup = _service(nodes, "ror_rag.search")[0]
    acme = "https://github.com/acmelab"  # the handle is lowercased; GitHub's URL is not
    for org, resolving in [(acme, org_lookup), (ROR, ror_lookup)]:
        membership = f"{PERSON}__{org}"
        statement = _statement(nodes, membership, "org:organization")
        assert {resolving, profile_lookup} <= set(_lookups(statement)), org
        link = _statement(nodes, PERSON, "org:hasMembership", membership)
        assert {resolving, profile_lookup} <= set(_lookups(link)), org
    # The stub's type and its cleaned name come from the ROR record.
    assert _lookups(_statement(nodes, ROR, "pulse:OrganizationType")) == [ror_lookup]
    assert _lookups(_statement(nodes, ROR, "schema:name")) == [ror_lookup]
    assert org_lookup in _lookups(
        _statement(nodes, acme, "pulse:githubOrganizationHandle"),
    )


# --- 5. model decisions rest on the inputs of the call ---------------------------


def test_model_call_records_the_retrievals_its_input_was_built_from(trace, monkeypatch):
    from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
    from pydantic_ai.models.function import FunctionModel

    import git_metadata_extractor.agents.llm.runtime as runtime_module
    from git_metadata_extractor.agents.llm.refiners.repository.agent import (
        RepositoryRefinerAgent,
        RepositoryRefinerInput,
    )
    from git_metadata_extractor.observation.evidence import activity, observe_provider
    from git_metadata_extractor.pipeline.stages.context_gather import (
        _clean_readme_for_llm,
    )
    from git_metadata_extractor.pipeline.stages.refine_with_llm import (
        _build_repo_context_summary,
        _fetch_epfl_graph_hits,
        _refine_entity,
    )

    prose = (
        "Tool turns calcium imaging recordings of the mouse visual cortex into "
        "behaviourally aligned latent embeddings that neuroscientists can compare "
        "across sessions, animals and recording rigs without retraining the model.\n\n"
        "Install it from the package index, point it at a folder of traces and a "
        "table of behavioural labels, and it fits a contrastive encoder whose "
        "output dimensions stay consistent between datasets. The same embedding "
        "can then be decoded into position, running speed or stimulus identity, "
        "and plotted next to the raw fluorescence to check what each axis encodes. "
        "Tutorials cover hippocampal place cells, motor cortex reaching tasks and "
        "electrophysiology from high density probes recorded in freely moving rats."
    )
    readme = (
        '<p align="center"><img src="https://example.org/logo.svg"></p>\n'
        "[![build](https://example.org/badge.svg)](https://example.org/ci)\n\n" + prose
    )

    class GitHub:
        def get_repository(self, full_name):
            return {
                "full_name": full_name,
                "name": "tool",
                "html_url": REPO,
                "description": "Latent embeddings for neural recordings",
            }

        def get_repository_readme(self, full_name):
            return readme

        def get_user(self, login):  # an unrelated person who quotes the repository
            return {
                "html_url": f"https://github.com/{login}",
                "bio": "Latent embeddings for neural recordings",
            }

    class EpflGraph:
        async def search(self, query, top_k, rerank):
            return [
                {
                    "category_id": "Q207011",
                    "name": "Neuroscience",
                    "depth": 2,
                    "parent_id": "Q420",
                    "score": 0.93,
                    "wikipedia_url": "https://en.wikipedia.org/wiki/Neuroscience",
                },
            ]

    github = observe_provider(GitHub(), "github")
    with activity("context_gather", kind="retrieval"):
        metadata = github.get_repository("acme/tool")
        raw_readme = github.get_repository_readme("acme/tool")
    with activity("PersonAgentV2.run", kind="rule_based"):
        github.get_user("bob")
    with activity("person_refiner", kind="refiner"), activity(
        "run_llm_analysis",
        kind="model",
    ):
        # Another model call's tool result holding the same text.
        observe_provider(GitHub(), "tool").get_repository("acme/tool")

    def lookup_lab(name: str) -> dict:
        """Look up a lab by name."""
        return {"url": "https://example.org/lab", "name": name}

    def respond(messages, info):
        if not any(isinstance(p, ToolReturnPart) for m in messages for p in m.parts):
            return ModelResponse(
                parts=[ToolCallPart("lookup_lab", {"name": "Mathis Lab"})],
            )
        answer = {
            "pulse:discipline": ["wd:Q207011"],
            "rationale": "Neural data analysis.",
        }
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, answer)])

    monkeypatch.setattr(
        runtime_module.V2LLMRuntime,
        "_resolve_model_config",
        lambda _self: {"model": "Qwen/Qwen4-35B-A3B", "provider": "openai-compatible"},
    )
    monkeypatch.setattr(
        runtime_module,
        "create_pydantic_ai_model",
        lambda _: FunctionModel(respond),
    )
    monkeypatch.setattr(runtime_module, "get_model_parameters", lambda _: {})

    repo = {"id": REPO, "type": "schema:SoftwareSourceCode", "schema:name": "tool"}
    gathered = {
        "repository": {
            "metadata": metadata,
            "readme_content": _clean_readme_for_llm(raw_readme),
        },
    }

    async def refine_with_llm(state):
        summary = _build_repo_context_summary(gathered_context=gathered)
        hits = await _fetch_epfl_graph_hits(
            provider=observe_provider(EpflGraph(), "epfl_graph_rag"),
            repo_context_summary=summary,
        )
        entity = state.payload["@graph"][0]
        _, patch, warnings = await _refine_entity(
            entity=entity,
            run_refiner=RepositoryRefinerAgent().run,
            type_label="repository",
            refiner_input=RepositoryRefinerInput(
                entity=deepcopy(entity),
                repo_context_summary={**summary, "epfl_graph_hits": hits},
            ),
            tools=[lookup_lab],
            semaphore=asyncio.Semaphore(1),
        )
        assert warnings == []
        entity.update(patch)

    graph = _run_stages([repo], ("refine_with_llm", refine_with_llm))
    nodes = _nodes(trace.document(graph))
    statement = _statement(nodes, REPO, "pulse:discipline")
    call = nodes[statement["prov:wasGeneratedBy"]["@id"]]
    assert call["gme:kind"] == "model"
    assert statement["gme:reason"] == "Neural data analysis."
    used = _ids(call["prov:used"])
    expected = [
        _service(nodes, "github.get_repository")[0],
        _service(nodes, "github.get_repository_readme")[
            0
        ],  # cleaned, cut: still its passages
        _service(nodes, "epfl_graph_rag.search")[0],
        _service(nodes, "tool.lookup_lab")[0],
    ]
    assert set(expected) <= set(used)
    assert _service(nodes, "github.get_user")[0] not in used  # out of the step's reach
    assert _service(nodes, "tool.get_repository")[0] not in used  # another call's tool
    # The activity carries the inputs once, not every statement.
    assert "gme:matchingQuery" not in statement
    json.dumps(nodes)  # serialisable as it stands


def test_model_inputs_without_a_trace_do_nothing():
    from git_metadata_extractor.observation.evidence import model_inputs

    with model_inputs({"entity": {"id": REPO}}):
        pass
