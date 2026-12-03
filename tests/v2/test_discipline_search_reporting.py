"""An empty EPFL Graph search is reported, not silent.

Over 100 repositories (2026-12-02) no repository got a discipline and no run
said why: the sources service answered every search with no categories because
its index was empty. A populated index always returns its nearest categories,
so an empty answer is worth a warning.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import TYPE_CHECKING

from git_metadata_extractor.pipeline.stages import rule_based_disciplines as stage
from git_metadata_extractor.pipeline.stages.models import AssembledOutput
from git_metadata_extractor.providers import epfl_graph_rag

if TYPE_CHECKING:
    import pytest


class _EmptySearch:
    async def search(self, query: str, **options: object) -> list[dict]:
        del query, options
        return []


class _Client:
    async def operation(self, name: str, payload: dict) -> SimpleNamespace:
        del name, payload
        return SimpleNamespace(status="ok", data={"categories": []})


def test_an_empty_discipline_search_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(stage, "current_sources_client", _Client)
    monkeypatch.setattr(
        epfl_graph_rag,
        "build_default_provider",
        lambda **_: _EmptySearch(),
    )
    assembled = AssembledOutput(
        root_entity={"@type": "schema:SoftwareSourceCode", "schema:name": "repo"},
    )

    tagged, warnings = asyncio.run(
        stage.tag_disciplines(assembled, readme_text="Microscopy image analysis"),
    )

    assert "pulse:discipline" not in tagged.root_entity
    expected = (
        "rule_based_disciplines: the EPFL Graph search returned no "
        "categories; no discipline assigned."
    )
    assert warnings == [expected]
