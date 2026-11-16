"""Generic scholar discovery and bounded retrieval via the sources HTTP service."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field
from pydantic_ai import Tool


def make_scholar_snapshot_tools(client) -> list[Tool]:
    """Build lazily; direct-mode clients never acquire snapshot retrieval tools."""
    if client is None or client.source_mode != "snapshot":
        return []

    async def invoke(operation, payload):
        result = await client.scholar_operation(operation, payload)
        return result.model_dump(mode="json", exclude_none=True)

    async def list_scholar_snapshots(
        dataset: str | None = None,
        limit: Annotated[int, Field(ge=1, le=200)] = 20,
        offset: Annotated[int, Field(ge=0, le=1000)] = 0,
    ) -> dict:
        """Discover catalog summaries in pages of 20; inspect selected IDs for details. This is not retrieval evidence."""
        return await invoke("list", {"dataset": dataset, "limit": limit, "offset": offset})

    async def inspect_scholar_snapshot(
        catalog_id: str, *, include_card: bool = True, include_schema: bool = False,
    ) -> dict:
        """Inspect a catalog entry and its data card before querying. Schema inspection may be unsupported."""
        return await invoke("inspect", {"catalog_id": catalog_id, "include_card": include_card, "include_schema": include_schema})

    async def search_scholar_snapshot(
        catalog_id: str,
        query: Annotated[str, Field(min_length=1, max_length=512)],
        mode: Literal["prefix", "contains"] = "prefix",
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Search a discovered snapshot's terms. Results include the actual dataset identity for citations."""
        return await invoke("search", {"catalog_id": catalog_id, "query": query, "mode": mode, "limit": limit})

    async def query_scholar_snapshot(
        catalog_id: str,
        query: Annotated[str, Field(min_length=1, max_length=16000)],
        max_rows: Annotated[int, Field(ge=1, le=100)] = 50,
    ) -> dict:
        """Run bounded read-only SPARQL SELECT on one catalog snapshot through sources.

        Inspect its card first. Sources validates the query and enforces row,
        execution and resource limits. Use list_source_evidence and cite_source
        for values copied from results; never infer original publication dates
        from the Rete snapshot build date.
        """
        return await invoke("query", {"catalog_id": catalog_id, "query": query, "max_rows": max_rows})

    return [Tool(function) for function in (
        list_scholar_snapshots, inspect_scholar_snapshot,
        search_scholar_snapshot, query_scholar_snapshot,
    )]


def make_scholar_tools(context, _options) -> list[Tool]:
    return make_scholar_snapshot_tools(context.providers.sources)
