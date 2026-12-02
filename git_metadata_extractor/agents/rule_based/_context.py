"""Read deterministic agent context without copying or reordering entities."""

from __future__ import annotations

from typing import Any


def collect_context_lists(
    context: dict[str, Any], *keys: str,
) -> list[dict[str, Any]]:
    entities: list[dict[str, Any]] = []
    for key in keys:
        value = context.get(key)
        if isinstance(value, list):
            entities.extend(item for item in value if isinstance(item, dict) and item)
    return entities


def collect_pipeline_entities(
    context: dict[str, Any], *, prefix: str,
) -> list[dict[str, Any]]:
    pipeline_outputs = context.get("pipeline_outputs")
    if not isinstance(pipeline_outputs, dict):
        return []

    entities: list[dict[str, Any]] = []
    for key, value in pipeline_outputs.items():
        if not isinstance(key, str):
            continue
        normalized = key.strip().lower()
        if normalized != prefix and not normalized.startswith(f"{prefix}:"):
            continue
        if isinstance(value, dict) and value:
            entities.append(value)
    return entities


def collect_known_persons(context: dict[str, Any]) -> list[dict[str, Any]]:
    persons = collect_context_lists(context, "known_persons", "persons")
    persons.extend(collect_pipeline_entities(context, prefix="person_agent"))
    return persons


def collect_known_organizations(context: dict[str, Any]) -> list[dict[str, Any]]:
    organizations = collect_context_lists(context, "known_organizations", "organizations")
    organizations.extend(collect_pipeline_entities(context, prefix="org_agent"))
    return organizations
