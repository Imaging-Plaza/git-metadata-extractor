"""V2_INFOSCIENCE_SOURCE_MODE=snapshot: Infoscience from its snapshot, the rest live.

The snapshot side keeps snapshot mode's rules: Infoscience never falls back to
the live API, every answer names its snapshot, the snapshot identity partitions
the pipeline cache and becomes the Infoscience output's source snapshot.
"""

# ruff: noqa: PLC0415
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from git_metadata_extractor.config import (
    direct_snapshot_providers,
    resolve_infoscience_source_mode,
)
from git_metadata_extractor.pipeline.stages.raw_projection import source_snapshot
from git_metadata_extractor.providers.base import ProviderError
from git_metadata_extractor.providers.snapshot import (
    SnapshotInfoscienceProvider,
    last_name_first,
)
from git_metadata_extractor.providers.sources_service import (
    SourcesClient,
    current_source_mode,
    current_source_snapshots,
    snapshot_sourced,
    sources_scope,
    uses_snapshots,
)

INFOSCIENCE = {
    "source": "infoscience",
    "id": "infoscience-fixture",
    "version": "2026-07-18",
}


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Ada Lovelace", "Lovelace, Ada"),
        ("Ada M. Lovelace", "Lovelace, Ada M."),
        ("  Ada   Lovelace ", "Lovelace, Ada"),
        ("Ludwig van Beethoven", "Beethoven, Ludwig van"),
        ("Lovelace, Ada", None),
        ("Lovelace", None),
        ("", None),
    ],
)
def test_last_name_first(name, expected):
    assert last_name_first(name) == expected


class RecordingClient:
    def __init__(self, answers):
        self.answers = answers
        self.queries = []

    def snapshot_lookup(self, provider, method, payload):
        assert (provider, method) == ("infoscience", "search_person")
        self.queries.append(payload["query"])
        return [dict(record) for record in self.answers.get(payload["query"], [])]


def test_person_search_merges_both_name_orders():
    client = RecordingClient(
        {
            "Ada Lovelace": [
                {"infosciencePersonIdentifier": "u1", "name": "Ada Lovelace-Byron"},
            ],
            "Lovelace, Ada": [
                {"infosciencePersonIdentifier": "u2", "name": "Lovelace, Ada"},
                {"infosciencePersonIdentifier": "u1", "name": "Ada Lovelace-Byron"},
            ],
        },
    )
    records = SnapshotInfoscienceProvider(client).search_person("Ada Lovelace")
    assert client.queries == ["Ada Lovelace", "Lovelace, Ada"]
    assert [record["infosciencePersonIdentifier"] for record in records] == ["u1", "u2"]


def test_person_search_does_not_reorder_a_single_word_or_a_sorted_name():
    client = RecordingClient({})
    provider = SnapshotInfoscienceProvider(client)
    assert provider.search_person("lovelace") == []
    assert provider.search_person("Lovelace, Ada") == []
    assert client.queries == ["lovelace", "Lovelace, Ada"]


def test_infoscience_source_mode_setting(monkeypatch):
    monkeypatch.delenv("V2_INFOSCIENCE_SOURCE_MODE", raising=False)
    assert resolve_infoscience_source_mode() == "direct"
    assert direct_snapshot_providers() == frozenset()
    monkeypatch.setenv("V2_INFOSCIENCE_SOURCE_MODE", " Snapshot ")
    assert direct_snapshot_providers() == frozenset({"infoscience"})
    monkeypatch.setenv("V2_INFOSCIENCE_SOURCE_MODE", "live")
    with pytest.raises(ValueError, match="V2_INFOSCIENCE_SOURCE_MODE"):
        resolve_infoscience_source_mode()


def test_client_serves_only_the_selected_snapshot_provider():
    calls = []

    def respond(request):
        calls.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "data": [{"name": "x"}],
                "service_version": "s",
                "snapshots": [INFOSCIENCE],
            },
        )

    async def exercise():
        plain = SourcesClient("http://sources", "token")
        mixed = SourcesClient(
            "http://sources",
            "token",
            snapshot_providers={"infoscience"},
            sync_transport=httpx.MockTransport(respond),
        )
        try:
            assert mixed.source_mode == "direct"
            assert mixed.cache_identity != plain.cache_identity
            with pytest.raises(ProviderError, match="snapshot"):
                plain.snapshot_lookup("infoscience", "search_person", {"query": "x"})
            with sources_scope(mixed):
                assert current_source_mode() == "direct"
                assert uses_snapshots()
                assert snapshot_sourced("infoscience")
                assert not snapshot_sourced("ror")
                with pytest.raises(ProviderError, match="ror"):
                    mixed.snapshot_lookup(
                        "ror",
                        "search_organizations",
                        {"query": "EPFL"},
                    )
                rows = await asyncio.to_thread(
                    mixed.snapshot_lookup,
                    "infoscience",
                    "search_person",
                    {"query": "x"},
                )
                assert rows == [{"name": "x"}]
                assert [
                    (item.source, item.id, item.version)
                    for item in current_source_snapshots()
                ] == [("infoscience", "infoscience-fixture", "2026-07-18")]
                # The Infoscience output now cites the snapshot, not the service build.
                node = source_snapshot("pulse:Infoscience")
                assert node["schema:name"] == "infoscience-fixture"
                assert node["schema:softwareVersion"] == "2026-07-18"
            with sources_scope(plain):
                assert not uses_snapshots()
                assert not snapshot_sourced("infoscience")
        finally:
            await plain.aclose()
            await mixed.aclose()

    asyncio.run(exercise())
    assert calls == ["/v2/snapshots/infoscience/search_person"]


def test_snapshot_answer_without_identity_is_refused_in_direct_mode():
    def respond(_request):
        return httpx.Response(
            200,
            json={"data": [], "service_version": "s", "snapshots": []},
        )

    async def exercise():
        client = SourcesClient(
            "http://sources",
            "token",
            snapshot_providers={"infoscience"},
            sync_transport=httpx.MockTransport(respond),
        )
        try:
            with pytest.raises(ProviderError, match="unavailable"):
                client.snapshot_lookup("infoscience", "search_person", {"query": "x"})
        finally:
            await client.aclose()

    asyncio.run(exercise())


def test_unavailable_manifest_keeps_a_direct_run_out_of_the_cache():
    from git_metadata_extractor.providers.sources_service import current_source_gaps

    async def exercise():
        client = SourcesClient(
            "http://sources",
            "token",
            snapshot_providers={"infoscience"},
            transport=httpx.MockTransport(lambda _request: httpx.Response(503)),
        )
        try:
            with sources_scope(client):
                assert not await client.prepare_snapshots()
                assert current_source_gaps() == [
                    "Snapshot manifest unavailable; extraction cache disabled",
                ]
        finally:
            await client.aclose()

    asyncio.run(exercise())


def test_client_rejects_unknown_or_redundant_snapshot_providers():
    with pytest.raises(ValueError, match="Unknown"):
        SourcesClient("http://sources", "token", snapshot_providers={"github"})
    with pytest.raises(ValueError, match="direct-mode"):
        SourcesClient(
            "http://sources",
            "token",
            source_mode="snapshot",
            snapshot_providers={"infoscience"},
        )


def test_composition_binds_infoscience_to_the_snapshot(monkeypatch):
    from git_metadata_extractor.providers.mock_orcid import MockORCIDProvider
    from git_metadata_extractor.providers.mock_ror import MockRORProvider
    from git_metadata_extractor.providers.runtime import (
        build_provider_resources,
        close_shared_providers,
        validate_provider_source_mode,
    )

    monkeypatch.setenv("V2_INFOSCIENCE_SOURCE_MODE", "snapshot")
    monkeypatch.setenv("SOURCES_API_URL", "http://sources")
    monkeypatch.setenv("SOURCES_API_TOKEN", "token")

    async def exercise():
        state = SimpleNamespace()
        resources = build_provider_resources(
            state,
            use_mock=True,
            include_rag=False,
            source_mode="direct",
        )
        try:
            bundle = resources.bundle
            assert isinstance(bundle.infoscience, SnapshotInfoscienceProvider)
            assert bundle.infoscience.client is bundle.sources
            assert bundle.sources.snapshot_providers == frozenset({"infoscience"})
            assert isinstance(bundle.ror, MockRORProvider)
            assert isinstance(bundle.orcid, MockORCIDProvider)
            validate_provider_source_mode(bundle, "direct")
            # The setting and the bundle must agree, in both directions.
            monkeypatch.setenv("V2_INFOSCIENCE_SOURCE_MODE", "direct")
            with pytest.raises(ValueError, match="V2_INFOSCIENCE_SOURCE_MODE"):
                validate_provider_source_mode(bundle, "direct")
        finally:
            await resources.aclose()
            await close_shared_providers(state)

    asyncio.run(exercise())


def test_composition_refuses_live_infoscience_when_snapshot_is_selected(monkeypatch):
    from git_metadata_extractor.providers.runtime import (
        build_provider_resources,
        validate_provider_source_mode,
    )

    monkeypatch.delenv("V2_INFOSCIENCE_SOURCE_MODE", raising=False)
    live = build_provider_resources(
        SimpleNamespace(),
        use_mock=True,
        include_rag=False,
        source_mode="direct",
    )
    monkeypatch.setenv("V2_INFOSCIENCE_SOURCE_MODE", "snapshot")
    try:
        with pytest.raises(ValueError, match="V2_INFOSCIENCE_SOURCE_MODE"):
            validate_provider_source_mode(live.bundle, "direct")
        monkeypatch.delenv("SOURCES_API_URL", raising=False)
        with pytest.raises(ValueError, match="SOURCES_API_URL"):
            build_provider_resources(
                SimpleNamespace(),
                use_mock=True,
                include_rag=False,
                source_mode="direct",
            )
    finally:
        asyncio.run(live.aclose())


def test_extraction_reads_only_infoscience_from_snapshots(tmp_path, monkeypatch):
    from git_metadata_extractor.providers.cache import ProviderCache
    from git_metadata_extractor.providers.runtime import build_provider_resources
    from git_metadata_extractor.services.extraction import (
        ExtractionOptions,
        execute_extraction,
    )

    monkeypatch.setenv("V2_PIPELINE_CACHE_ENABLED", "true")
    monkeypatch.setenv("V2_SOURCE_MODE", "direct")
    monkeypatch.delenv("V2_INFOSCIENCE_SOURCE_MODE", raising=False)
    version = ["2026-07-18"]
    paths = []
    live_resources = build_provider_resources(
        SimpleNamespace(),
        use_mock=True,
        include_rag=False,
    )
    live = live_resources.bundle

    def descriptor():
        return {**INFOSCIENCE, "version": version[0]}

    def respond(request):
        path = request.url.path
        paths.append(path)
        if path == "/v2/snapshots/manifest":
            data = {
                "fingerprint": version[0],
                "sources": {
                    "infoscience": {
                        **descriptor(),
                        "available": True,
                        "methods": [
                            "search_person",
                            "search_orgunit",
                            "search_publications",
                        ],
                    },
                },
            }
            return httpx.Response(
                200,
                json={"data": data, "service_version": "fixture", "snapshots": []},
            )
        if path.startswith("/v2/snapshots/infoscience/"):
            method = path.rsplit("/", 1)[-1]
            data = getattr(live.infoscience, method)(**json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "data": data,
                    "service_version": "fixture",
                    "snapshots": [descriptor()],
                },
            )
        return httpx.Response(
            200,
            json={"data": {}, "service_version": "fixture", "snapshots": []},
        )

    async def exercise():
        options = ExtractionOptions(
            source_url="https://github.com/octocat/Hello-World",
            agent_runtime="rule_based",
            source_mode="direct",
            read_only=True,
            include_run_report=True,
        )
        cache = ProviderCache(tmp_path / "cache.db")
        plain = await execute_extraction(options, providers=live, cache=cache)

        monkeypatch.setenv("V2_INFOSCIENCE_SOURCE_MODE", "snapshot")
        client = SourcesClient(
            "http://sources",
            "token",
            snapshot_providers={"infoscience"},
            transport=httpx.MockTransport(respond),
            sync_transport=httpx.MockTransport(respond),
        )
        mixed = live.model_copy(
            update={
                "sources": client,
                "infoscience": SnapshotInfoscienceProvider(client),
            },
        )
        try:
            first = await execute_extraction(options, providers=mixed, cache=cache)
            second = await execute_extraction(options, providers=mixed, cache=cache)
            version[0] = "2026-12-01"
            third = await execute_extraction(options, providers=mixed, cache=cache)
        finally:
            await client.aclose()
        return plain, first, second, third

    try:
        plain, first, second, third = asyncio.run(exercise())
    finally:
        asyncio.run(live_resources.aclose())

    # A new snapshot identity is a different extraction; the same one is reused.
    assert [r.cache_hit for r in (plain, first, second, third)] == [
        False,
        False,
        True,
        False,
    ]
    assert {r.response.source_mode for r in (plain, first, third)} == {"direct"}
    assert [item.source for item in first.response.run_report.source_snapshots] == [
        "infoscience",
    ]
    assert plain.response.run_report.source_snapshots == []
    snapshot_paths = {path for path in paths if path.startswith("/v2/snapshots/")}
    assert "/v2/snapshots/manifest" in snapshot_paths
    assert any(path.startswith("/v2/snapshots/infoscience/") for path in snapshot_paths)
    # ROR and ORCID stay on their direct providers.
    assert not any(
        path.startswith(("/v2/snapshots/ror/", "/v2/snapshots/orcid/"))
        for path in paths
    )
