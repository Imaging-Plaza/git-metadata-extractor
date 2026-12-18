"""Qwen4 garbles forced tool calls, so it must be allowed to choose."""

from __future__ import annotations

import pytest

from git_metadata_extractor.agents.llm.model_config import create_pydantic_ai_model


@pytest.mark.parametrize(
    ("model", "forced"),
    [("Qwen/Qwen4-35B-A3B", False), ("openai/gpt-oss-120b", True)],
)
def test_only_affected_models_are_exempt_from_forced_tool_calls(
    monkeypatch: pytest.MonkeyPatch, model: str, *, forced: bool,
) -> None:
    monkeypatch.setenv("RCP_TOKEN", "test")
    built = create_pydantic_ai_model(
        {
            "provider": "openai-compatible",
            "model": model,
            "base_url": "http://llm.invalid/v1",
            "api_key_env": "RCP_TOKEN",
        },
    )
    assert built.profile.openai_supports_tool_choice_required is forced
