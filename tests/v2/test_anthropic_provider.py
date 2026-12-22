"""Claude models through pydantic-ai's Anthropic model, with a spending cap.

No request leaves the process: the HTTP client gets a mock transport that
answers like the Messages API.
"""

from __future__ import annotations

import asyncio
import functools
import json
import re

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai.models.anthropic import AnthropicModel

from git_metadata_extractor.agents.llm import model_config, spend_guard
from git_metadata_extractor.agents.llm.runtime import LLMRuntimeError, V2LLMRuntime

KEY_ENV = "GME_ANTHROPIC_API_KEY"


class _Answer(BaseModel):
    name: str


class _LinkedAnswer(BaseModel):
    """Property names as the extractor's answers have them."""

    model_config = ConfigDict(populate_by_name=True)

    id: str = Field(alias="@id")
    name: str = Field(alias="schema:name")


def _message(answer: dict, *, usage: dict | None = None) -> dict:
    """The answer as JSON text, the way a prompted answer arrives."""
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": [{"type": "text", "text": json.dumps(answer)}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": usage or {"input_tokens": 10_000, "output_tokens": 2_000},
    }


@pytest.fixture
def claude(monkeypatch, tmp_path):
    """Every LLM profile on Claude Haiku, answered by a mock Messages API."""
    monkeypatch.setenv("V2_LLM_PROVIDER_OVERRIDE", "anthropic")
    monkeypatch.setenv("V2_LLM_MODEL_OVERRIDE", "claude-haiku-5-5")
    monkeypatch.setenv("V2_LLM_API_KEY_ENV_OVERRIDE", KEY_ENV)
    monkeypatch.setenv(KEY_ENV, "test-key")
    monkeypatch.setenv(spend_guard.FILE_ENV, str(tmp_path / "spend.json"))
    monkeypatch.delenv(spend_guard.LIMIT_ENV, raising=False)
    requests: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=_message({"name": "EPFL"}))

    monkeypatch.setattr(
        spend_guard, "guarded_http_client",
        functools.partial(spend_guard.guarded_http_client, transport=httpx.MockTransport(answer)),
    )
    model_config._anthropic_client.cache_clear()  # noqa: SLF001 - one client per key and process
    yield requests
    model_config._anthropic_client.cache_clear()  # noqa: SLF001


def test_the_provider_override_moves_every_profile_to_anthropic(claude) -> None:  # noqa: ARG001
    configs = model_config.load_model_config("run_llm_analysis")
    assert configs
    for config in configs:
        assert config["provider"] == "anthropic"
        assert config["model"] == "claude-haiku-5-5"
        assert config["api_key_env"] == KEY_ENV
        assert "base_url" not in config


def test_claude_gets_no_temperature_and_an_explicit_effort(monkeypatch) -> None:
    params = model_config.get_model_parameters(
        {"provider": "anthropic", "model": "claude-haiku-5-5", "max_retries": 3, "temperature": 0.2,
         "max_tokens": 16000},
    )
    assert "temperature" not in params
    assert params["extra_body"] == {"output_config": {"effort": "medium"}}
    monkeypatch.setenv("V2_ANTHROPIC_EFFORT", "low")
    params = model_config.get_model_parameters({"provider": "anthropic", "model": "claude-haiku-5-5"})
    assert params["extra_body"] == {"output_config": {"effort": "low"}}


def test_a_structured_answer_comes_back_and_the_request_lets_the_model_choose(claude) -> None:
    result = asyncio.run(V2LLMRuntime().run_json_prompt(
        system_prompt="Name the organisation.", user_prompt="EPFL", output_type=_Answer,
    ))
    assert result.payload == {"name": "EPFL"}
    assert result.provider == "anthropic"
    [body] = claude
    assert body["model"] == "claude-haiku-5-5"
    if hasattr(AnthropicModel, "_infer_tool_choice"):  # pydantic-ai 1.30, as in the image
        assert body.get("tool_choice", {"type": "auto"})["type"] == "auto"
    assert "temperature" not in body
    assert body["output_config"] == {"effort": "medium"}
    assert "thinking" not in body  # the model's default: adaptive


def test_no_tool_schema_carries_names_claude_refuses(claude, monkeypatch) -> None:
    """Claude refuses tool property names outside ``[a-zA-Z0-9_.-]``."""
    answer = {"@id": "https://ror.org/02s376052", "schema:name": "EPFL"}
    monkeypatch.setattr(
        spend_guard, "guarded_http_client",
        functools.partial(
            spend_guard.guarded_http_client,
            transport=httpx.MockTransport(
                lambda request: (claude.append(json.loads(request.content)),
                                 httpx.Response(200, json=_message(answer)))[1],
            ),
        ),
    )
    model_config._anthropic_client.cache_clear()  # noqa: SLF001
    result = asyncio.run(V2LLMRuntime().run_json_prompt(
        system_prompt="Name the organisation.", user_prompt="EPFL", output_type=_LinkedAnswer,
    ))
    assert result.payload in (answer, {"id": answer["@id"], "name": "EPFL"})
    [body] = claude
    for tool in body.get("tools", []):
        assert all(re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", key)
                   for key in tool["input_schema"].get("properties", {}))
    system = json.dumps(body["system"])
    assert "schema:name" in system  # the schema travels in the prompt
    assert "Always respond" not in system  # nor does it ask for an answer before the tools


def test_every_response_is_priced_into_the_running_total(claude) -> None:  # noqa: ARG001
    asyncio.run(V2LLMRuntime().run_json_prompt(system_prompt="s", user_prompt="u", output_type=_Answer))
    total = spend_guard.ledger().total()
    assert total["responses"] == 1
    assert total["usd"] == pytest.approx((10_000 * 0.10 + 2_000 * 0.50) / 1e6)


def test_no_request_is_sent_once_the_cap_is_reached(claude, monkeypatch) -> None:
    monkeypatch.setenv(spend_guard.LIMIT_ENV, "0.0015")
    asyncio.run(V2LLMRuntime().run_json_prompt(system_prompt="s", user_prompt="u", output_type=_Answer))
    assert len(claude) == 1  # $0.002 spent: past the cap
    with pytest.raises(LLMRuntimeError):
        asyncio.run(V2LLMRuntime().run_json_prompt(system_prompt="s", user_prompt="u", output_type=_Answer))
    assert len(claude) == 1


def test_prices_follow_the_long_prompt_rate_and_cache_factors() -> None:
    short = spend_guard.response_cost("claude-haiku-5-5", {"input_tokens": 10_000, "output_tokens": 1_000})
    assert short == pytest.approx((10_000 * 0.10 + 1_000 * 0.50) / 1e6)
    long = spend_guard.response_cost("claude-haiku-5-5", {"input_tokens": 150_000, "output_tokens": 1_000})
    assert long == pytest.approx((150_000 * 0.50 + 1_000 * 2.50) / 1e6)
    cached = spend_guard.response_cost(
        "claude-haiku-5-5",
        {"input_tokens": 100, "cache_creation_input_tokens": 1_000, "cache_read_input_tokens": 10_000,
         "output_tokens": 0},
    )
    assert cached == pytest.approx((100 + 1_000 * 1.25 + 10_000 * 0.10) * 0.10 / 1e6)
    assert spend_guard.response_cost("some-other-model", {"input_tokens": 1}) is None


def test_the_total_is_shared_through_its_file(tmp_path) -> None:
    path = str(tmp_path / "spend.json")
    spend_guard.SpendLedger(path).add(1.5)
    spend_guard.SpendLedger(path).add(None)
    assert spend_guard.SpendLedger(path).total() == {"usd": 1.5, "responses": 2, "unpriced": 1}
