"""Round-trip the provenance writer through a live, empty Oxigraph.

`test_provenance.py` checks the statement text offline. What the statements do
depends on the store: Oxigraph 0.4 keeps an RDF-star quoted triple as the
annotation's subject, 0.5 a reifier that `rdf:reifies` it (RDF 1.2). Text that
only one of them reads back passed every offline test and found nothing on the
other, so run this against each version the stacks deploy:

    docker run -d --rm -p 127.0.0.1:7979:7878 ghcr.io/oxigraph/oxigraph:0.5.14 \
        serve --location /data --bind 0.0.0.0:7878
    GME_TEST_OXIGRAPH_URL=http://127.0.0.1:7979 pytest -m live_store tests/v2/test_provenance_live.py

The test clears the store, so it refuses one that holds anything.
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone

import pytest

from git_metadata_extractor.api import graph as graph_api
from git_metadata_extractor.store.oxigraph import OxigraphStore
from git_metadata_extractor.unify import provenance
from git_metadata_extractor.unify.history import Withdrawal

pytestmark = [pytest.mark.live_store]

CANONICAL = "urn:pulse:graph:canonical"
NAME = "http://schema.org/name"
SOURCE = "urn:pulse:output:run-b:github"
RUN = "urn:pulse:run:run-b"
WITHDRAWALS = [
    Withdrawal(
        subject="urn:c",
        prop="schema:name",
        value="C",
        is_reference=False,
        source_graph="urn:pulse:output:run-a:github",
        invalidated_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        invalidated_by=RUN,
    ),
    # No date: still a tombstone, so still exempt from the prune.
    Withdrawal(
        subject="urn:d",
        prop="schema:name",
        value="D",
        is_reference=False,
        source_graph="urn:pulse:output:run-a:github",
        invalidated_at=None,
        invalidated_by=RUN,
    ),
]


@pytest.fixture(autouse=True)
def _require_live_marker_selection(pytestconfig: pytest.Config) -> None:
    if "live_store" not in (pytestconfig.getoption("-m") or ""):
        pytest.skip("live_store tests run only when selected with -m live_store")


@pytest.fixture
def store() -> OxigraphStore:
    url = os.environ.get("GME_TEST_OXIGRAPH_URL")
    if not url:
        pytest.skip("GME_TEST_OXIGRAPH_URL is not set")
    live = OxigraphStore(url, timeout=60)
    if asyncio.run(live.named_graphs()):
        pytest.fail(
            f"{url} holds data; point GME_TEST_OXIGRAPH_URL at an empty, throwaway store",
        )
    return live


def _annotation(subject: str, value: str) -> provenance.Annotation:
    return provenance.Annotation(
        subject=subject,
        prop="schema:name",
        value=value,
        is_reference=False,
        source_graph=SOURCE,
        kind="most-complete-source",
    )


async def _pass(
    store: OxigraphStore,
    annotations: list[provenance.Annotation],
    day: int,
) -> None:
    existing = await provenance.read_existing(store)
    now = f"2026-12-{day:02d}T00:00:00+00:00"
    for statement in provenance.build_statements(
        annotations,
        [],
        existing,
        now=now,
        withdrawals=WITHDRAWALS,
    ):
        await store.update(statement)
    await store.update(provenance.prune_statement(CANONICAL))


async def _annotations(store: OxigraphStore) -> list[tuple[str, int, str]]:
    rows = await store.select(
        f"""PREFIX pulse: <{provenance.PULSE}>
        SELECT ?s ?count ?first WHERE {{
          GRAPH <{provenance.PROV_GRAPH}> {{
            ?x pulse:observationCount ?count ; pulse:firstObservedOn ?first
          }}
          {provenance.annotated_triple()}
          BIND(SUBJECT(?t) AS ?s)
        }} ORDER BY ?s""",
    )
    return [
        (row["s"]["value"], int(row["count"]["value"]), row["first"]["value"][:10])
        for row in rows
    ]


async def _tombstones(store: OxigraphStore) -> int:
    rows = await store.select(
        f"SELECT (COUNT(*) AS ?n) WHERE {{ GRAPH <{provenance.PROV_GRAPH}> "
        f"{{ ?x <{provenance.INVALIDATED_BY}> ?by }} }}",
    )
    return int(rows[0]["n"]["value"])


async def _scenario(store: OxigraphStore) -> None:
    await store.update(
        f'INSERT DATA {{ GRAPH <{CANONICAL}> {{ <urn:a> <{NAME}> "A" . <urn:b> <{NAME}> "B" . }} }}',
    )
    both = [_annotation("urn:a", "A"), _annotation("urn:b", "B")]

    await _pass(store, both, 1)
    assert await _annotations(store) == [
        ("urn:a", 1, "2026-12-01"),
        ("urn:b", 1, "2026-12-01"),
    ]
    assert await _tombstones(store) == len(WITHDRAWALS)

    await _pass(store, both, 2)
    assert await _annotations(store) == [
        ("urn:a", 2, "2026-12-01"),
        ("urn:b", 2, "2026-12-01"),
    ]
    assert await _tombstones(store) == len(WITHDRAWALS)

    # b stops winning: its annotation describes a triple that is not canonical.
    await store.update(
        f'DELETE DATA {{ GRAPH <{CANONICAL}> {{ <urn:b> <{NAME}> "B" . }} }}',
    )
    await _pass(store, both, 3)
    assert await _annotations(store) == [("urn:a", 3, "2026-12-01")]
    assert await _tombstones(store) == len(WITHDRAWALS)

    response = await graph_api.graph_provenance("token", subject="urn:a", prop=None)
    assert [
        (record.value, record.observation_count) for record in response.records
    ] == [("A", 3)]
    response = await graph_api.graph_provenance("token", subject="urn:c", prop=None)
    assert [record.withdrawn_by for record in response.records] == [RUN]


def test_the_writer_round_trips_through_the_store(
    store: OxigraphStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(graph_api, "_store", lambda: store)
    try:
        asyncio.run(_scenario(store))
    finally:
        asyncio.run(store.update("CLEAR ALL"))
