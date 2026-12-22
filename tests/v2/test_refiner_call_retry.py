"""A refiner call that times out is tried once more, within the stage deadline."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from git_metadata_extractor.agents.llm.refiners.call import (
    run_refiner_call,
    stage_deadline,
)
from git_metadata_extractor.agents.llm.refiners.person.agent import (
    PersonRefinerAgent,
    PersonRefinerInput,
)
from git_metadata_extractor.agents.llm.runtime import LLMTimeoutError

_PROMPT = {
    "system_prompt": "Refine.",
    "user_prompt": 'Refine this.\n\n```json\n{"name": "x"}\n```',
    "output_type": dict,
    "tools": [],
}


class _Runtime:
    """Hangs on the first ``hangs`` calls, then answers."""

    def __init__(self, hangs: int, payload: dict | None = None) -> None:
        self.hangs = hangs
        self.calls = 0
        self.payload = payload or {}

    async def run_json_prompt(self, **_kwargs):
        self.calls += 1
        if self.calls <= self.hangs:
            await asyncio.sleep(10)
        return SimpleNamespace(payload=self.payload)


def test_a_call_that_hangs_once_is_answered_by_the_second_attempt() -> None:
    runtime = _Runtime(hangs=1, payload={"answer": 1})
    result = asyncio.run(
        run_refiner_call(runtime, timeout=0.05, what="x — refiner LLM call", **_PROMPT),
    )
    assert result.payload == {"answer": 1}
    assert runtime.calls == 2


def test_a_call_that_hangs_twice_fails_with_a_timeout() -> None:
    runtime = _Runtime(hangs=2)
    with pytest.raises(LLMTimeoutError, match=r"^x — refiner LLM call timed out after 0\.1s$"):
        asyncio.run(
            run_refiner_call(runtime, timeout=0.05, what="x — refiner LLM call", **_PROMPT),
        )
    assert runtime.calls == 2


def test_no_retry_when_the_stage_has_no_room_for_one() -> None:
    runtime = _Runtime(hangs=1)

    async def call():
        with stage_deadline(0.08):
            await run_refiner_call(runtime, timeout=0.05, what="x", **_PROMPT)

    with pytest.raises(LLMTimeoutError):
        asyncio.run(call())
    assert runtime.calls == 1


def test_a_retry_is_made_when_the_stage_has_room() -> None:
    runtime = _Runtime(hangs=1, payload={"answer": 2})

    async def call():
        with stage_deadline(5):
            return await run_refiner_call(runtime, timeout=0.05, what="x", **_PROMPT)

    assert asyncio.run(call()).payload == {"answer": 2}
    assert runtime.calls == 2


def test_the_person_refiner_retries_a_hung_call() -> None:
    runtime = _Runtime(hangs=1, payload={"schema:name": "Ada Lovelace"})
    agent = PersonRefinerAgent(llm_runtime=runtime, llm_call_timeout_seconds=0.05)
    patch = asyncio.run(agent.run(refiner_input=PersonRefinerInput(
        entity={"id": "https://github.com/ada", "schema:name": "ada"},
        repo_context_summary={},
    )))
    assert patch.get("schema:name") == "Ada Lovelace"
    assert runtime.calls == 2
