"""Bound refiner evidence before serialization and every subsequent model request.

The budget counts UTF-8 bytes, an upper bound for byte-fallback/BPE text
tokenizers (including the deployed GPT-OSS model), not characters/4. JSON
escaping, schemas, history and protocol/output reserves are accounted for.
This deliberately trades some context capacity for a model-independent bound
within that tokenizer family. Deployments with smaller windows must configure
their window explicitly; no context size is inferred from a model name.
"""

from __future__ import annotations

import inspect
import json
import logging
import os
from contextvars import ContextVar
from copy import copy
from functools import wraps
from typing import Any

from pydantic import BaseModel, Field, model_validator
from pydantic_ai import Tool
from pydantic_ai.messages import ModelMessagesTypeAdapter, ToolReturnPart

from git_metadata_extractor.observation.evidence import model_inputs

logger = logging.getLogger(__name__)
_MIN_TEXT_BYTES = 128
_MIN_PAYLOAD_BYTES = 512


class RefinerInputBudget(BaseModel):
    context_tokens: int = Field(default=131072, ge=4096)
    input_tokens: int = Field(default=64000, ge=1024)
    output_tokens: int = Field(default=8192, ge=256)
    protocol_tokens: int = Field(default=8192, ge=1024)
    prompt_bytes: int = Field(default=24000, ge=512)
    tool_bytes: int = Field(default=8000, ge=512)

    @model_validator(mode="after")
    def valid_headroom(self):
        if self.input_tokens + self.output_tokens > self.context_tokens:
            message = "refiner input plus output reserve exceeds model context"
            raise ValueError(message)
        if self.protocol_tokens >= self.input_tokens:
            message = "refiner protocol reserve must leave room for input"
            raise ValueError(message)
        return self

    @classmethod
    def from_env(cls):
        return cls(**{
            name: int(os.environ[f"V2_REFINER_{name.upper()}"])
            for name in cls.model_fields
            if f"V2_REFINER_{name.upper()}" in os.environ
        })


active_budget: ContextVar[RefinerInputBudget | None] = ContextVar("refiner_input_budget", default=None)

# Never shorten an identifier or source descriptor into a different assertion.
# Whole excess records may be omitted, with an explicit selection marker.
_ATOMIC = frozenset({
    "id", "@id", "type", "@type", "identifiers", "idSource", "schema:name",
    "schema:identifier", "schema:url", "membership_id", "person_id", "org_id",
    "ror_id", "repo_id", "entity_id", "query_id", "catalog_id", "snapshot_id",
    "repo_handle", "repository_handle", "github_handle", "record_url", "doi",
    "snapshots", "snapshot", "dataset_identity", "source_snapshot", "provenance",
    "upstream", "upstream_metadata", "service_version", "_source_facts", "_source",
    "pulse:ror", "pulse:orcidIdentifier", "pulse:githubUsername",
    "pulse:githubOrganizationHandle", "pulse:githubRepositoryIdentifier", "pulse:githubRepositoryHandle",
    "url", "uri", "source_url", "source_id", "dataset", "dataset_id", "fingerprint", "sha256",
    "pulse:repositoryType", "pulse:OrganizationType", "pulse:discipline",
    "org:role", "org:organization", "status", "error",
})
_ENTITY_FACTS = _ATOMIC | frozenset({
    "schema:description", "schema:keywords", "schema:programmingLanguage",
    "_description", "_keywords", "_homepage", "_primary_language", "_company",
    "_bio", "_location", "schema:email", "pulse:infosciencePersonIdentifier",
    "pulse:infoscienceOrganizationIdentifier", "pulse:repositoryHandle",
})
_NOTICE = {
    "truncated": True,
    "note": "Selected evidence only; text may be a verbatim prefix and lists incomplete. Omission is not negative evidence. Use tools for further records.",
}


def _error(message):
    from git_metadata_extractor.agents.llm.runtime import (  # noqa: PLC0415 - avoid runtime/refiner import cycle
        LLMRuntimeError,
    )

    return LLMRuntimeError(message)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def json_bytes(value: Any) -> int:
    return len(_json(value).encode("utf-8"))


def _schemas(output_type, tools) -> dict:
    return {
        "output": output_type.model_json_schema() if hasattr(output_type, "model_json_schema") else {},
        "tools": [
            {"name": tool.name, "description": tool.description,
             "parameters": tool.function_schema.json_schema}
            for item in tools or []
            for tool in [item if hasattr(item, "function_schema") else Tool(item)]
        ],
    }


def prompt_cost(system_prompt, user_prompt, output_type, tools) -> int:
    return (len(system_prompt.encode("utf-8")) + len(user_prompt.encode("utf-8"))
            + json_bytes(_schemas(output_type, tools)))


def _excerpt(value: str, cap: int) -> str:
    return value.encode("utf-8")[:cap].decode("utf-8", errors="ignore")


def _shrink(value, text_cap, record_cap, *, key=""):
    if key in _ATOMIC:
        return value
    if isinstance(value, str):
        return _excerpt(value, text_cap)
    if isinstance(value, list):
        # Keep complete identities within each selected record; never slice IDs.
        return [_shrink(item, text_cap, record_cap, key="id" if isinstance(item, str) and key.endswith("_ids") else "")
                for item in value[:record_cap]]
    if isinstance(value, dict):
        # SPARQL JSON encodes identifiers under `value`, not `id`. Truncating
        # that string invents a different RDF term, including for blank nodes.
        if value.get("type") in ("uri", "bnode") and "value" in value:
            return value
        required = {k: v for k, v in value.items() if k in _ATOMIC}
        optional = [(k, v) for k, v in value.items() if k not in _ATOMIC]
        return {**required, **{k: _shrink(v, text_cap, record_cap, key=k)
                             for k, v in optional[:max(8, record_cap)]}}
    return value


def _bounded(value: dict, cap: int, *, project_entity=False) -> dict:
    projected = dict(value)
    entity = value.get("entity")
    selected = False
    if project_entity and isinstance(entity, dict):
        projected["entity"] = {k: v for k, v in entity.items() if k in _ENTITY_FACTS}
        selected = projected["entity"] != entity
    if not selected and json_bytes(projected) <= cap:
        return projected
    projected["input_selection"] = _NOTICE
    if json_bytes(projected) <= cap:
        return projected
    text_cap, record_cap = 4096, 25
    while True:
        result = _shrink(projected, text_cap, record_cap)
        result["input_selection"] = _NOTICE
        if json_bytes(result) <= cap:
            return result
        if text_cap == _MIN_TEXT_BYTES and record_cap == 1:
            message = "Refiner essential identity/source evidence cannot fit input budget"
            raise _error(message)
        text_cap, record_cap = max(_MIN_TEXT_BYTES, text_cap // 2), max(1, record_cap // 2)


def bound_tool_result(value: Any, cap: int) -> Any:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json", by_alias=True)
    if json_bytes(value) <= cap:
        return value
    if isinstance(value, dict):
        return _bounded(value, cap)
    # Lists/strings need an envelope to make selection visible to the model.
    return _bounded({"result": value}, cap)


def prepare_prompt(*, system_prompt, user_prompt, output_type, tools, budget):
    available = min(budget.prompt_bytes, budget.input_tokens - budget.protocol_tokens
                    - prompt_cost(system_prompt, "", output_type, tools))
    prefix, separator, tail = user_prompt.partition("```json\n")
    if not separator:
        message = "Refiner prompt requires a structured JSON evidence payload"
        raise _error(message)
    body, suffix = tail.rsplit("\n```", 1)
    framing = prefix + separator + "\n```" + suffix
    cap = available - len(framing.encode("utf-8"))
    if cap < _MIN_PAYLOAD_BYTES:
        message = "Refiner fixed instructions/tool schemas exhaust input budget"
        raise _error(message)
    payload = _bounded(json.loads(body), cap, project_entity=True)
    result = prefix + separator + _json(payload) + "\n```" + suffix
    logger.info("Refiner input selection: original_bytes=%d selected_bytes=%d limit=%d",
                len(user_prompt.encode("utf-8")), len(result.encode("utf-8")), available)
    return result


async def run_refiner_prompt(runtime, **kwargs):
    """Keep test/runtime injection unchanged while scoping production safeguards.

    The evidence payload the model is shown becomes the call's recorded input:
    the retrievals it was built from are what the decision rests on.
    """
    try:
        budget = RefinerInputBudget.from_env()
    except ValueError as exc:
        message = f"Invalid refiner input budget: {exc}"
        raise _error(message) from exc
    kwargs["user_prompt"] = prepare_prompt(**kwargs, budget=budget)
    payload = json.loads(kwargs["user_prompt"].partition("```json\n")[2].rsplit("\n```", 1)[0])
    token = active_budget.set(budget)
    try:
        with model_inputs(payload):
            return await runtime.run_json_prompt(**kwargs)
    finally:
        active_budget.reset(token)


def bound_tool(tool, budget):
    """Copy tool schemas/flags; observe original results before selecting evidence."""
    original = tool if hasattr(tool, "function_schema") else Tool(tool)
    function = original.function

    if inspect.iscoroutinefunction(function):
        @wraps(function)
        async def wrapped(*args, **kwargs):
            return bound_tool_result(await function(*args, **kwargs), budget.tool_bytes)
    else:
        @wraps(function)
        def wrapped(*args, **kwargs):
            return bound_tool_result(function(*args, **kwargs), budget.tool_bytes)

    bounded = copy(original)
    bounded.function = wrapped
    bounded.function_schema = copy(original.function_schema)
    bounded.function_schema.function = wrapped
    return bounded


def history_guard(*, budget, output_type, tools):
    """Pydantic-AI calls this before *each* request, including retries/tools.

    Keep message pairing intact. If accumulated model reasoning or indispensable
    identities alone exhaust the window, fail explicitly before remote rejection.
    Tool selection never changes the independently recorded source observations.
    """
    fixed = json_bytes(_schemas(output_type, tools)) + budget.protocol_tokens

    def process(messages):
        if len(ModelMessagesTypeAdapter.dump_json(messages)) + fixed <= budget.input_tokens:
            return messages
        selected = [copy(message) for message in messages]
        returns = sum(isinstance(part, ToolReturnPart) for message in selected for part in message.parts)
        cap = min(budget.tool_bytes, max(512, budget.input_tokens // (2 * max(1, returns))))
        for message in selected:
            message.parts = [copy(part) for part in message.parts]
            for part in message.parts:
                if isinstance(part, ToolReturnPart):
                    part.content = bound_tool_result(part.content, cap)
        if len(ModelMessagesTypeAdapter.dump_json(selected)) + fixed > budget.input_tokens:
            message = "Refiner accumulated history/essential evidence exceeds input budget"
            raise _error(message)
        return selected

    return process


def prepare_tools_and_history(*, budget, output_type, tools):
    """Apply refiner safeguards without altering ordinary agent tool setup."""
    if budget is None:
        return tools, {}
    bounded_tools = [bound_tool(tool, budget) for tool in tools or []]
    return bounded_tools, {"history_processors": [history_guard(
        budget=budget, output_type=output_type, tools=bounded_tools,
    )]}
