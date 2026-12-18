"""Scholar tools preserve backend selection, authenticated transport and evidence."""

# ruff: noqa: PLC0415, ARG001, ARG002, ARG005
import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError

from git_metadata_extractor.agents.llm.tool_defaults import default_tool_catalog
from git_metadata_extractor.agents.models import ProviderSet
from git_metadata_extractor.agents.tool_catalog import ToolContext
from git_metadata_extractor.providers.sources_service import (
    SourcesClient,
    current_source_gaps,
    current_source_snapshots,
    sources_scope,
)

NAMES = {"list_scholar_snapshots", "inspect_scholar_snapshot", "search_scholar_snapshot", "query_scholar_snapshot"}


@pytest.mark.parametrize(("name", "query"), [
    ("search_scholar_snapshot", "a" * 513),
    ("query_scholar_snapshot", "a" * 16001),
], ids=["search", "query"])
def test_tool_schema_rejects_inputs_beyond_sources_contract(name, query):
    async def run():
        client = SourcesClient("http://sources:8001", "test-token", source_mode="snapshot")
        try:
            context = ToolContext(providers=ProviderSet(github=None, sources=client))
            tool = next(tool for tool in default_tool_catalog().build("person_agent", context) if tool.name == name)
            with pytest.raises(ValidationError):
                tool.function_schema.validator.validate_python({"catalog_id": "epfl-person", "query": query})
        finally:
            await client.aclose()
    asyncio.run(run())


@pytest.mark.parametrize("role", ["repo_agent", "person_agent", "org_agent", "article_agent", "membership_agent", "contribution_agent", "context_summary_agent", "context_scout"])
def test_snapshot_agents_receive_scholar_tools_only_with_snapshot_client(role):
    async def run():
        for mode in ("direct", "snapshot"):
            client = SourcesClient("http://sources:8001", "test-token", source_mode=mode)
            try:
                context = ToolContext(providers=ProviderSet(github=None, sources=client))
                tools = default_tool_catalog().build(role, context)
                names = [tool.name for tool in tools]
                assert len(names) == len(set(names))
                assert NAMES.intersection(names) == (NAMES if mode == "snapshot" else set())
            finally:
                await client.aclose()
    asyncio.run(run())


def test_scholar_discovery_is_not_observed_but_queries_are_citable():
    from git_metadata_extractor.observation.evidence import (
        activity,
        evidence_tools,
        observe_tool,
    )
    from git_metadata_extractor.observation.query_log import QueryLog, query_log_var

    descriptor = {"source": "epfl", "id": "snapshot-42", "version": "digest-42", "catalog_id": "epfl-person"}
    calls = []

    def handler(request):
        assert request.headers["authorization"] == "Bearer test-token"
        payload = json.loads(request.content)
        calls.append((request.url.path, payload))
        discovery = request.url.path.endswith(("/list", "/inspect"))
        return httpx.Response(200, json={
            "data": {"entries": [{"name": "Ada", "url": "https://example.org/ada"}]},
            "service_version": "0.1.0", "snapshots": [] if discovery else [descriptor],
        })

    async def run():
        client = SourcesClient("http://sources:8001", "test-token", source_mode="snapshot", transport=httpx.MockTransport(handler))
        log = QueryLog("scholar-test", "/v2/extract")
        token = query_log_var.set(log)
        try:
            with sources_scope(client), activity("person_agent", kind="agent", entity_id="urn:person:ada"):
                context = ToolContext(providers=ProviderSet(github=None, sources=client))
                tools = {tool.name: observe_tool(tool) for tool in default_tool_catalog().build("person_agent", context)}
                await tools["list_scholar_snapshots"].function()
                await tools["inspect_scholar_snapshot"].function("epfl-person")
                assert current_source_snapshots() == []
                result = await tools["search_scholar_snapshot"].function("epfl-person", "Ada")
                assert result["snapshots"][0]["catalog_id"] == "epfl-person"
                assert current_source_snapshots()[0].id == "snapshot-42"
                query = "SELECT ?s WHERE { ?s ?p ?o } LIMIT 5"
                await tools["query_scholar_snapshot"].function("epfl-person", query, max_rows=5)
                listing, cite = evidence_tools()
                evidence = next(item for item in listing() if item["service"] == "tool.query_scholar_snapshot")
                assert "https://example.org/ada" in evidence["sources"]
                assert cite(property="schema:name", value="Ada", query_id=evidence["query_id"])["accepted"]
                assert not cite(property="schema:name", value="Invented", query_id=evidence["query_id"])["accepted"]
                assert not current_source_gaps()
                actual = log.evidence.queries[evidence["query_id"]]
                assert query in json.dumps(actual)
        finally:
            query_log_var.reset(token)
            await client.aclose()
    asyncio.run(run())
    assert calls == [
        ("/v2/scholar-snapshots/list", {"dataset": None, "limit": 20, "offset": 0}),
        ("/v2/scholar-snapshots/inspect", {"catalog_id": "epfl-person", "include_card": True, "include_schema": False}),
        ("/v2/scholar-snapshots/search", {"catalog_id": "epfl-person", "query": "Ada", "mode": "prefix", "limit": 20}),
        ("/v2/scholar-snapshots/query", {"catalog_id": "epfl-person", "query": "SELECT ?s WHERE { ?s ?p ?o } LIMIT 5", "max_rows": 5}),
    ]


@pytest.mark.parametrize("operation", ["search", "query"])
def test_scholar_execution_without_dataset_identity_is_invalid(operation):
    async def run():
        client = SourcesClient("http://sources:8001", "test-token", source_mode="snapshot", transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"data": {"rows": []}})))
        try:
            with sources_scope(client):
                result = await client.scholar_operation(operation, {"catalog_id": "epfl-person", "query": "Ada"})
                assert result.status == "invalid_response"
                assert current_source_gaps()
                assert current_source_snapshots() == []
        finally:
            await client.aclose()
    asyncio.run(run())


def test_direct_client_refuses_scholar_invocation_without_network():
    def handler(request):
        pytest.fail("Direct mode must never issue a snapshot request")

    async def run():
        client = SourcesClient("http://sources:8001", "test-token", transport=httpx.MockTransport(handler))
        try:
            result = await client.scholar_operation("query", {"catalog_id": "epfl-person", "query": "SELECT * WHERE {?s ?p ?o}"})
            assert result.status == "unsupported"
        finally:
            await client.aclose()
    asyncio.run(run())


def test_scholar_query_rejects_identity_for_a_different_catalog_entry():
    async def run():
        client = SourcesClient("http://sources:8001", "test-token", source_mode="snapshot", transport=httpx.MockTransport(lambda request: httpx.Response(200, json={
            "data": {"rows": []}, "snapshots": [{"source": "epfl", "id": "42", "version": "42", "catalog_id": "wrong-entry"}],
        })))
        try:
            with sources_scope(client):
                result = await client.scholar_operation("query", {"catalog_id": "epfl-person", "query": "SELECT * WHERE {?s ?p ?o}"})
                assert result.status == "invalid_response"
                assert current_source_snapshots() == []
                assert current_source_gaps()
        finally:
            await client.aclose()
    asyncio.run(run())


def test_hybrid_person_refinement_can_use_snapshot_tools():
    from git_metadata_extractor.pipeline.stages.models import ReconciledEntities
    from git_metadata_extractor.pipeline.stages.refine_with_llm import (
        run_refine_with_llm_stage,
    )

    class Refiner:
        async def run(self, *, refiner_input, tools):
            search = next(tool for tool in tools if tool.name == "search_scholar_snapshot")
            result = await search.function("epfl-person", "Ada")
            return {"schema:name": result["data"]["name"]}

    async def run():
        client = SourcesClient("http://sources:8001", "test-token", source_mode="snapshot", transport=httpx.MockTransport(lambda request: httpx.Response(200, json={
            "data": {"name": "Ada Lovelace"}, "snapshots": [{"source": "epfl", "id": "42", "version": "42", "catalog_id": "epfl-person"}],
        })))
        try:
            reconciled = ReconciledEntities(entities={"persons": [{"id": "https://github.com/ada", "@type": "schema:Person", "schema:name": "Ada"}]})
            with sources_scope(client):
                # A name is kept only when a source ties it to the account.
                context = {"repository": {"readme_content": "Maintainer: Ada Lovelace (@ada)"}}
                result = await run_refine_with_llm_stage(reconciled=reconciled, gathered_context=context, person_refiner=Refiner(), providers=ProviderSet(github=None, sources=client))
            assert result.reconciled.entities["persons"][0]["schema:name"] == "Ada Lovelace"
            assert result.failed_count == 0
        finally:
            await client.aclose()
    asyncio.run(run())
