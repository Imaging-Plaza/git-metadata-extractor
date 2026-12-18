"""Refiner budgets cover serialized Unicode, identity, schemas and tool history."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from pydantic_ai import Tool

# ruff: noqa: PLR2004 -- explicit fixture sizes exercise byte-budget boundaries
from pydantic_ai.messages import (
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import FunctionModel

import git_metadata_extractor.agents.llm.runtime as runtime_module
from git_metadata_extractor.agents.llm.refiners.input_budget import (
    RefinerInputBudget,
    bound_tool_result,
    history_guard,
    json_bytes,
    prepare_prompt,
    prompt_cost,
)
from git_metadata_extractor.agents.llm.refiners.repository.agent import (
    RepositoryRefinerAgent,
    RepositoryRefinerInput,
)
from git_metadata_extractor.agents.llm.runtime import LLMRuntimeError


def _payload(prompt):
    return json.loads(prompt.split("```json\n", 1)[1].rsplit("\n```", 1)[0])


def test_scipy_sized_entity_keeps_target_and_domain_evidence():
    calls = []

    class Runtime:
        async def run_json_prompt(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(payload={})

    entity = {
        "id": "https://github.com/scipy/scipy", "type": "schema:SoftwareSourceCode",
        "identifiers": {"uuid": "original-uuid", "github": "scipy/scipy"},
        "idSource": "GitHub", "schema:name": "scipy", "pulse:repositoryType": "pulse:Other",
        "_description": "Scientific computing in Python",
        "_gathered_context": {"contributors": [{"login": f"user{i}", "bio": "界🙂" * 1000} for i in range(250)]},
        "schema:author": [f"https://github.com/user{i}" for i in range(10000)],
    }
    asyncio.run(RepositoryRefinerAgent(llm_runtime=Runtime()).run(
        refiner_input=RepositoryRefinerInput(entity=entity, repo_context_summary={
            "readme_excerpt": "SciPy provides algorithms for scientific computing.",
        }),
    ))
    assert len(calls) == 1
    prompt = calls[0]["user_prompt"]
    assert len(prompt.encode("utf-8")) < 24000
    sent = _payload(prompt)
    assert sent["entity"]["id"] == entity["id"]
    assert sent["entity"]["identifiers"] == entity["identifiers"]
    assert sent["entity"]["idSource"] == "GitHub"
    assert sent["entity"]["pulse:repositoryType"] == "pulse:Other"
    assert "Scientific computing" in prompt
    assert "SciPy provides" in prompt
    assert "_gathered_context" not in sent["entity"]
    assert len(entity["schema:author"]) == 10000  # input graph is untouched


def test_tool_result_preserves_snapshot_identity_and_reports_omissions():

    snapshot = {"snapshot_id": "observed-v7", "dataset": "infoscience", "upstream": {"export_date": "2024-01-01"}}
    value = {"status": "ok", "snapshots": [snapshot], "service_version": "0.2.0", "data": {
        "rows": [{"id": f"https://doi.org/10.1234/{i}", "title": "界🙂" * 600} for i in range(300)],
    }}
    result = bound_tool_result(value, 8000)
    assert json_bytes(result) <= 8000
    assert result["snapshots"] == [snapshot]
    assert result["service_version"] == "0.2.0"
    assert result["input_selection"]["truncated"] is True
    assert result["data"]["rows"][0]["id"] == value["data"]["rows"][0]["id"]
    assert len(value["data"]["rows"]) == 300


@pytest.mark.parametrize("binding_type", ["uri", "bnode"])
def test_sparql_binding_identifiers_survive_tool_result_selection(binding_type):
    prefix = "https://example.org/" if binding_type == "uri" else "node-"
    identifier = prefix + "identity-segment" * 100
    rows = [{
        "subject": {"type": binding_type, "value": identifier + str(i)},
        "title": {"type": "literal", "value": "科学🙂" * 1000},
    } for i in range(100)]
    snapshot = {"snapshot_id": "observed-v7", "upstream": {"export_date": "2024-01-01"}}
    value = {"status": "ok", "snapshots": [snapshot], "data": {
        "head": {"vars": ["subject", "title"]},
        "results": {"bindings": rows},
    }}

    result = bound_tool_result(value, RefinerInputBudget().tool_bytes)

    assert json_bytes(result) <= RefinerInputBudget().tool_bytes
    assert result["snapshots"] == [snapshot]
    assert result["input_selection"]["truncated"] is True
    selected = result["data"]["results"]["bindings"]
    assert 0 < len(selected) < len(rows)
    for original, retained in zip(rows, selected, strict=False):
        assert retained["subject"] == original["subject"]
    assert len(value["data"]["results"]["bindings"]) == 100


def test_prompt_budget_includes_schema_system_and_tool_definitions():

    def lookup(query: str) -> dict:
        """Retrieve observed source records."""
        return {"query": query}

    tools = [Tool(lookup)]
    budget = RefinerInputBudget(context_tokens=32000, input_tokens=16000,
                                output_tokens=4000, protocol_tokens=2000, prompt_bytes=12000)
    user = "Inspect\n```json\n" + json.dumps({"entity": {"id": "repo", "schema:name": "科学"},
        "repo_context_summary": {"readme_excerpt": "界🙂" * 20000}}) + "\n```"
    bounded = prepare_prompt(system_prompt="system " * 1000, user_prompt=user,
                             output_type=None, tools=tools, budget=budget)
    assert prompt_cost("system " * 1000, bounded, None, tools) + budget.protocol_tokens <= budget.input_tokens
    assert _payload(bounded)["entity"]["id"] == "repo"
    assert "input_selection" in _payload(bounded)


def test_essential_identity_is_not_silently_truncated():

    user = "```json\n" + json.dumps({"entity": {"id": "x" * 100000}}) + "\n```"
    with pytest.raises(LLMRuntimeError, match=r"identity|essential"):
        prepare_prompt(system_prompt="system", user_prompt=user, output_type=None,
                       tools=[], budget=RefinerInputBudget())


def test_fixed_scaffolding_cannot_consume_output_reserve():

    with pytest.raises(ValueError, match="output reserve"):
        RefinerInputBudget(context_tokens=8000)
    with pytest.raises(LLMRuntimeError, match="fixed instructions"):
        prepare_prompt(system_prompt="界" * 25000, user_prompt='```json\n{"entity":{"id":"repo"}}\n```',
                       output_type=None, tools=[], budget=RefinerInputBudget())


def test_real_runtime_bounds_tools_and_preserves_model_call_pairing(monkeypatch):


    calls = []
    original = {"snapshots": [{"snapshot_id": "observed-v7", "upstream": {"export_date": "2024-01-01"}}],
                "data": {"rows": [{"id": f"paper-{i}", "title": "界🙂" * 3000} for i in range(200)]}}

    async def lookup(query: str) -> dict:
        """Read actual snapshot records."""
        assert query == "scipy"
        return original

    def respond(messages, info):
        calls.append(messages)
        assert len(ModelMessagesTypeAdapter.dump_json(messages)) < RefinerInputBudget().input_tokens
        assert info.model_settings["max_tokens"] == RefinerInputBudget().output_tokens
        if len(calls) == 1:
            return ModelResponse(parts=[ToolCallPart("lookup", {"query": "scipy"}, "lookup-1")])
        returns = [part for message in messages for part in message.parts if isinstance(part, ToolReturnPart)]
        assert len(returns) == 1
        assert returns[0].tool_call_id == "lookup-1"
        assert json_bytes(returns[0].content) <= RefinerInputBudget().tool_bytes
        assert returns[0].content["snapshots"] == original["snapshots"]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"pulse:discipline": ["wd:Q336"]})])

    monkeypatch.setattr(runtime_module.V2LLMRuntime, "_resolve_model_config", lambda _self: {"model": "test", "provider": "test"})
    monkeypatch.setattr(runtime_module, "create_pydantic_ai_model", lambda _: FunctionModel(respond))
    monkeypatch.setattr(runtime_module, "get_model_parameters", lambda _: {})
    patch = asyncio.run(RepositoryRefinerAgent().run(
        refiner_input=RepositoryRefinerInput(entity={"id": "https://github.com/scipy/scipy", "schema:name": "scipy"}),
        tools=[Tool(lookup)],
    ))
    assert patch == {"pulse:discipline": ["wd:Q336"]}
    assert len(calls) == 2
    assert len(original["data"]["rows"]) == 200


def test_history_guard_reduces_accumulated_tool_results_without_changing_observations():


    returns = [ToolReturnPart("lookup", {"data": "界" * 5000, "snapshot_id": f"observed-{i}"}, f"call-{i}") for i in range(10)]
    messages = [ModelRequest(parts=[UserPromptPart("target ID: repo")]),
                ModelResponse(parts=[ToolCallPart("lookup", {}, f"call-{i}") for i in range(10)]),
                ModelRequest(parts=returns)]
    selected = history_guard(budget=RefinerInputBudget(), output_type=None, tools=[])(messages)
    assert len(selected) == len(messages)
    assert len(selected[-1].parts) == 10
    for i, part in enumerate(selected[-1].parts):
        assert part.tool_call_id == f"call-{i}"
        assert part.content["snapshot_id"] == f"observed-{i}"
        assert part.content["input_selection"]["truncated"] is True
    assert returns[0].content["data"] == "界" * 5000


def test_many_entity_ids_are_complete_selected_records_not_broken_iris():

    ids = [f"https://github.com/科学者-{i}" for i in range(10000)]
    user = "Inspect\n```json\n" + json.dumps({"repo_handle": "scipy/scipy", "existing_person_ids": ids,
        "readme_text": "Attribution: 科学者 maintains this project."}) + "\n```"
    result = _payload(prepare_prompt(system_prompt="system", user_prompt=user, output_type=None,
                                    tools=[], budget=RefinerInputBudget()))
    assert result["repo_handle"] == "scipy/scipy"
    assert 0 < len(result["existing_person_ids"]) < len(ids)
    assert result["existing_person_ids"] == ids[:len(result["existing_person_ids"])]
    assert "Attribution" in result["readme_text"]
    assert result["input_selection"]["truncated"] is True


@pytest.mark.parametrize("configured, expected", [("25", 4), ("2", 2)])
def test_refiner_stops_repeated_tool_roundtrips(monkeypatch, configured, expected):
    monkeypatch.setenv("V2_LLM_REQUEST_LIMIT", configured)
    calls = []
    answers = []

    async def lookup(query: str) -> dict:
        """Retrieve a small record."""
        return {"id": query}

    def respond(messages, info):
        # After the limit the refiner may ask once more, without tools, for an
        # answer; a model that still only calls tools then fails with the limit.
        (calls if info.function_tools else answers).append(messages)
        return ModelResponse(parts=[ToolCallPart("lookup", {"query": "repo"}, f"lookup-{len(calls) + len(answers)}")])

    monkeypatch.setattr(runtime_module.V2LLMRuntime, "_resolve_model_config", lambda _self: {"model": "test", "provider": "test"})
    monkeypatch.setattr(runtime_module, "create_pydantic_ai_model", lambda _: FunctionModel(respond))
    monkeypatch.setattr(runtime_module, "get_model_parameters", lambda _: {})
    with pytest.raises(LLMRuntimeError, match="request_limit"):
        asyncio.run(RepositoryRefinerAgent().run(
            refiner_input=RepositoryRefinerInput(entity={"id": "https://github.com/acme/repo"}),
            tools=[Tool(lookup)],
        ))
    assert len(calls) == expected
    assert 1 <= len(answers) <= runtime_module._FINAL_ANSWER_REQUESTS
