"""Guards around a provider call: time limits and answers in the wrong form."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from git_metadata_extractor.agents.llm.runtime import (
    _accepting_json_text,
    _drop_spelled_out_nulls,
    _request_timeout,
)
from git_metadata_extractor.models import InternalModel


def test_connecting_fails_fast_while_the_answer_may_take_long() -> None:
    timeout = _request_timeout(120.0)
    assert (timeout.connect, timeout.read) == (2.0, 120.0)


def test_a_shorter_request_timeout_also_bounds_connecting() -> None:
    assert _request_timeout(1.0).connect == 1.0


def test_a_spelled_out_null_is_not_a_value() -> None:
    payload = {"org:role": "None", "name": "Nonesuch", "tags": ["null", "a", None], "n": {"x": " none "}}
    assert _drop_spelled_out_nulls(payload) == {
        "org:role": None, "name": "Nonesuch", "tags": ["a", None], "n": {"x": None},
    }


class _Answer(InternalModel):
    title: str
    identifiers: dict[str, str | None]


def test_a_nested_object_may_arrive_as_json_text() -> None:
    answer = _accepting_json_text(_Answer).model_validate(
        {"title": "[1] pet", "identifiers": '{"handle": "a/b", "doi": "None"}'},
    )
    assert answer.model_dump() == {
        "title": "[1] pet", "identifiers": {"handle": "a/b", "doi": None},
    }


def test_text_that_looks_like_json_stays_text_in_a_valid_answer() -> None:
    answer = _accepting_json_text(_Answer).model_validate(
        {"title": '["pet"]', "identifiers": {"handle": "a/b"}},
    )
    assert answer.title == '["pet"]'


def test_an_answer_that_is_simply_wrong_is_still_rejected() -> None:
    with pytest.raises(ValidationError):
        _accepting_json_text(_Answer).model_validate({"title": "x", "identifiers": "{oops"})


def test_connection_attempts_are_retried_by_the_transport() -> None:
    from git_metadata_extractor.agents.llm import model_config

    client = model_config._http_client()
    assert client is model_config._http_client()
    assert client._transport._pool._retries == model_config._CONNECT_RETRIES


def test_a_refiner_that_used_up_its_requests_still_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The search results gathered within the limit become the answer."""
    import asyncio

    from pydantic_ai.messages import ModelResponse, ToolCallPart, UserPromptPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    import git_metadata_extractor.agents.llm.runtime as runtime_module
    from git_metadata_extractor.agents.llm.refiners.input_budget import run_refiner_prompt

    class _Patch(InternalModel):
        ror: str | None = None

    last_prompts: list[str] = []

    def model(messages, info: AgentInfo) -> ModelResponse:
        if info.function_tools:
            return ModelResponse(parts=[ToolCallPart("search", {"query": "SDSC"})])
        last_prompts.extend(
            part.content for part in messages[-1].parts if isinstance(part, UserPromptPart)
        )
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, {"ror": "https://ror.org/02hdt9m26"})],
        )

    async def search(query: str) -> str:
        return f"Swiss Data Science Center ({query})"

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(runtime_module, "load_model_config", lambda _analysis: [{"provider": "openai", "model": "gpt-test"}])
    monkeypatch.setattr(runtime_module, "validate_config", lambda _config: True)
    monkeypatch.setattr(runtime_module, "create_pydantic_ai_model", lambda _config: FunctionModel(model))

    result = asyncio.run(
        run_refiner_prompt(
            runtime_module.V2LLMRuntime(), system_prompt="Resolve.",
            user_prompt="Resolve this organisation.\n\n```json\n{\"name\": \"SDSC\"}\n```",
            output_type=_Patch, tools=[search],
        ),
    )
    payload = result.payload if isinstance(result.payload, dict) else result.payload.model_dump()
    assert payload["ror"] == "https://ror.org/02hdt9m26"
    assert last_prompts == [runtime_module._FINAL_ANSWER_PROMPT]


def test_unrun_tool_calls_are_dropped_before_the_final_answer() -> None:
    from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart

    from git_metadata_extractor.agents.llm.runtime import _history_for_final_answer

    returned = ModelRequest(parts=[ToolReturnPart("search", "hit", tool_call_id="1")])
    history = _history_for_final_answer(
        [returned, ModelResponse(parts=[ToolCallPart("search", {"q": "x"}, tool_call_id="2")])],
    )
    assert history is not None
    assert len(history) == 1
    assert history[0].parts[0] == returned.parts[0]
    assert _history_for_final_answer([ModelRequest(parts=[])]) is None



_SEARCHES_WITHIN_THE_LIMIT = 3


def test_a_refiner_whose_last_answer_was_refused_at_the_limit_still_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """A run can reach its limit just after an answer failed validation.

    The last request then carries only the retry prompt, yet the search
    results before it are still there to answer from."""
    import asyncio

    from pydantic_ai.messages import ModelResponse, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    import git_metadata_extractor.agents.llm.runtime as runtime_module
    from git_metadata_extractor.agents.llm.refiners.input_budget import (
        run_refiner_prompt,
    )

    class _Patch(InternalModel):
        ror: str | None = None

    searched: list[int] = []

    def model(_messages, info: AgentInfo) -> ModelResponse:
        answer = info.output_tools[0].name
        if not info.function_tools:
            return ModelResponse(parts=[ToolCallPart(answer, {"ror": "https://ror.org/02hdt9m26"})])
        if len(searched) < _SEARCHES_WITHIN_THE_LIMIT:
            searched.append(1)
            return ModelResponse(parts=[ToolCallPart("search", {"query": "SDSC"})])
        return ModelResponse(parts=[ToolCallPart(answer, {"ror": ["not", "a", "string"]})])

    async def search(query: str) -> str:
        return f"Swiss Data Science Center ({query})"

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(runtime_module, "load_model_config", lambda _analysis: [{"provider": "openai", "model": "gpt-test"}])
    monkeypatch.setattr(runtime_module, "validate_config", lambda _config: True)
    monkeypatch.setattr(runtime_module, "create_pydantic_ai_model", lambda _config: FunctionModel(model))

    result = asyncio.run(
        run_refiner_prompt(
            runtime_module.V2LLMRuntime(), system_prompt="Resolve.",
            user_prompt='Resolve this organisation.\n\n```json\n{"name": "SDSC"}\n```',
            output_type=_Patch, tools=[search],
        ),
    )
    payload = result.payload if isinstance(result.payload, dict) else result.payload.model_dump()
    assert payload["ror"] == "https://ror.org/02hdt9m26"


def test_no_final_answer_without_a_tool_result() -> None:
    from pydantic_ai.messages import ModelRequest, RetryPromptPart, UserPromptPart

    from git_metadata_extractor.agents.llm.runtime import _history_for_final_answer

    refused = ModelRequest(parts=[RetryPromptPart("bad answer", tool_name="final_result", tool_call_id="1")])
    assert _history_for_final_answer([ModelRequest(parts=[UserPromptPart("go")]), refused]) is None
