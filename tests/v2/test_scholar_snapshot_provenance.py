"""A queried Rete materialization and its upstream export are distinct entities."""
# ruff: noqa: SLF001 - directly exercise the scoped identity accumulator
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from pyshacl import validate
from rdflib import RDF, Graph, Literal, Namespace, URIRef

from git_metadata_extractor.pipeline.stages.extraction_run import build_extraction_run
from git_metadata_extractor.providers.sources_service import (
    SnapshotDescriptor,
    SourcesClient,
    current_source_gaps,
    current_source_snapshots,
    sources_scope,
)

ROOT = Path(__file__).resolve().parents[2]
PULSE = Namespace("https://open-pulse.epfl.ch/ontology#")
PROV = Namespace("http://www.w3.org/ns/prov#")
SCHEMA = Namespace("http://schema.org/")
DCTERMS = Namespace("http://purl.org/dc/terms/")


def run_document(*snapshots):
    async def exercise():
        client = SourcesClient("http://sources", "test", source_mode="snapshot")
        try:
            with sources_scope(client):
                client._observe_snapshots(list(snapshots))
                return build_extraction_run(
                    run_id="lineage", seeds=["https://github.com/o/r"],
                    started_at=datetime(2026, 11, 16, tzinfo=timezone.utc),
                    ended_at=datetime(2026, 11, 16, 0, 1, tzinfo=timezone.utc),
                    package_name="gme", package_version="test",
                )
        finally:
            await client.aclose()
    return asyncio.run(exercise())


def rdf_document(document):
    context = json.loads((ROOT / "git_metadata_extractor/schema/generated/context.jsonld").read_text(encoding="utf-8"))["@context"]
    return Graph().parse(data=json.dumps({"@context": context, **document}), format="json-ld")


def lineage_shapes():
    shapes = Graph()
    for layer in ("raw", "provenance"):
        shapes.parse(ROOT / f"vendor/open-pulse-ontology/src/ontology/ontology-shapes-{layer}.ttl")
    return shapes


def descriptor(catalog_id="ror/ror-v1.54.rete", version="etag-abc"):
    return SnapshotDescriptor.model_validate({
        "source": "ror", "id": catalog_id, "version": version, "catalog_id": catalog_id,
        "rete": {"url": "https://data.graphplaza.com/" + catalog_id,
                 "format_version": "0x08", "engine": "rete 0.7.3",
                 "identity": {"etag": version, "content_length": 1024}},
        "upstream": [{"id": "ror-v1.54", "title": "ROR public data dump",
                      "url": "https://doi.org/10.5281/zenodo.13965926",
                      "version": "1.54", "date": "2024-10-21", "evidence": []}],
    })


def test_multiple_catalog_files_of_same_dataset_are_not_identity_conflicts():
    async def exercise():
        client = SourcesClient("http://sources", "test", source_mode="snapshot")
        try:
            with sources_scope(client):
                client._observe_snapshots([descriptor(), descriptor("ror/older.rete", "etag-old")])
                assert {item.catalog_id for item in current_source_snapshots()} == {"ror/ror-v1.54.rete", "ror/older.rete"}
                assert not current_source_gaps()
        finally:
            await client.aclose()
    asyncio.run(exercise())


def test_extraction_links_rete_file_to_original_export():
    async def exercise():
        client = SourcesClient("http://sources", "test", source_mode="snapshot")
        try:
            with sources_scope(client):
                client._observe_snapshots([descriptor()])
                result = build_extraction_run(run_id="lineage", seeds=["https://github.com/o/r"],
                    started_at=datetime.now(timezone.utc), package_name="gme", package_version="test")
                graph = {node["@id"]: node for node in result["@graph"]}
                run = graph["urn:pulse:run:lineage"]
                rete = graph[run["prov:used"][0]["@id"]]
                assert rete["schema:url"]["@id"].endswith("ror-v1.54.rete")
                original = graph[rete["prov:wasDerivedFrom"][0]["@id"]]
                assert original["schema:version"] == "1.54"
                assert original["http://purl.org/dc/terms/date"] == "2024-10-21"
                assert original["schema:url"]["@id"] == "https://doi.org/10.5281/zenodo.13965926"
                assert original["@id"] != rete["@id"]
        finally:
            await client.aclose()
    asyncio.run(exercise())


def test_rdf_lineage_conforms_to_patched_closed_snapshot_and_run_shapes():
    graph = rdf_document(run_document(descriptor(), descriptor("ror/older.rete", "etag-old")))
    run = URIRef("urn:pulse:run:lineage")
    snapshots = list(graph.objects(run, PROV.used))
    assert len(snapshots) == 2  # noqa: PLR2004 - two distinct queried artifacts
    assert all(isinstance(snapshot, URIRef) for snapshot in snapshots)
    originals = {original for snapshot in snapshots for original in graph.objects(snapshot, PROV.wasDerivedFrom)}
    assert len(originals) == 1  # same original export, two materializations
    original = originals.pop()
    assert (original, RDF.type, PROV.Entity) in graph
    assert (original, SCHEMA.version, Literal("1.54")) in graph
    assert (original, DCTERMS.date, Literal("2024-10-21")) in graph
    assert not list(graph.triples((None, SCHEMA.datePublished, None)))
    conforms, _, report = validate(graph, shacl_graph=lineage_shapes())
    assert conforms, report


@pytest.mark.parametrize("broken_link", ["used", "derived"])
def test_shacl_rejects_untyped_or_literal_lineage_targets(broken_link):
    graph = rdf_document(run_document(descriptor()))
    run = URIRef("urn:pulse:run:lineage")
    snapshot = graph.value(run, PROV.used)
    original = graph.value(snapshot, PROV.wasDerivedFrom)
    if broken_link == "used":
        graph.set((run, PROV.used, original))  # prov:Entity alone is not a SourceSnapshot
    else:
        graph.set((snapshot, PROV.wasDerivedFrom, Literal("export")))
    conforms, _, _ = validate(graph, shacl_graph=lineage_shapes())
    assert not conforms


def test_unknown_upstream_version_and_date_never_use_upload_metadata():
    snapshot = descriptor().model_copy(deep=True)
    snapshot.upstream[0].version = None
    snapshot.upstream[0].date = None
    snapshot.rete.built_at = "2026-11-14T09:00:00Z"
    snapshot.rete.identity.last_modified = "Sun, 15 Nov 2026 10:00:00 GMT"
    graph = rdf_document(run_document(snapshot))
    rete = graph.value(URIRef("urn:pulse:run:lineage"), PROV.used)
    original = graph.value(rete, PROV.wasDerivedFrom)
    assert graph.value(original, SCHEMA.version) is None
    assert graph.value(original, DCTERMS.date) is None
    assert graph.value(original, SCHEMA.datePublished) is None
    assert graph.value(original, PROV.generatedAtTime) is None


def test_changed_identity_of_same_catalog_entry_invalidates_only_that_entry():
    async def exercise():
        client = SourcesClient("http://sources", "test", source_mode="snapshot")
        try:
            with sources_scope(client):
                client._observe_snapshots([descriptor(), descriptor("ror/older.rete", "etag-old")])
                client._observe_snapshots([descriptor(version="etag-changed")])
                assert [item.catalog_id for item in current_source_snapshots()] == ["ror/older.rete"]
                assert current_source_gaps()
                # A later response cannot restore an identity already in conflict.
                client._observe_snapshots([descriptor()])
                assert [item.catalog_id for item in current_source_snapshots()] == ["ror/older.rete"]
        finally:
            await client.aclose()
    asyncio.run(exercise())


def test_rdf_retains_build_http_identity_and_upstream_metadata_evidence():
    payload = descriptor().model_dump()
    payload["rete"].update({
        "built_at": "2026-11-14T09:00:00Z",
        "identity": {
            "etag": '"artifact-42"',
            "last_modified": "Sun, 15 Nov 2026 10:00:00 GMT",
            "content_length": 1024,
            "header_sha256": "abc123",
        },
    })
    payload["upstream"][0]["evidence"] = [{
        "source": "data_card", "field": "source_version", "value": "1.54",
    }]
    snapshot = SnapshotDescriptor.model_validate(payload)
    graph = rdf_document(run_document(snapshot))
    rete = graph.value(URIRef("urn:pulse:run:lineage"), PROV.used)
    original = graph.value(rete, PROV.wasDerivedFrom)
    assert graph.value(rete, PROV.generatedAtTime).toPython() == datetime(2026, 11, 14, 9, tzinfo=timezone.utc)
    assert graph.value(original, DCTERMS.date) == Literal("2024-10-21")
    assert not list(graph.triples((None, SCHEMA.datePublished, None)))
    properties = {
        str(graph.value(node, SCHEMA.name)): graph.value(node, SCHEMA.value).toPython()
        for node in graph.objects(rete, SCHEMA.additionalProperty)
    }
    assert properties == {
        "rete.format_version": "0x08",
        "rete.engine": "rete 0.7.3",
        "http.etag": '"artifact-42"',
        "http.last_modified": "Sun, 15 Nov 2026 10:00:00 GMT",
        "http.content_length": 1024,
        "http.header_sha256": "abc123",
    }
    evidence = list(graph.objects(original, SCHEMA.additionalProperty))
    assert len(evidence) == 1
    assert (evidence[0], RDF.type, SCHEMA.PropertyValue) in graph
    assert graph.value(evidence[0], SCHEMA.name) == Literal("source_version")
    assert graph.value(evidence[0], SCHEMA.value) == Literal("1.54")
    assert graph.value(evidence[0], SCHEMA.description) == Literal("data_card")
    assert (rete, PROV.wasDerivedFrom, evidence[0]) not in graph
    conforms, _, report = validate(graph, shacl_graph=lineage_shapes())
    assert conforms, report


def test_shared_upstream_retains_metadata_evidence_from_each_materialization():
    snapshots = []
    for catalog_id, origin in [("ror/card.rete", "data_card"), ("ror/header.rete", "rete_header")]:
        payload = descriptor(catalog_id).model_dump()
        payload["upstream"][0]["evidence"] = [{"source": origin, "field": "version", "value": "1.54"}]
        snapshots.append(SnapshotDescriptor.model_validate(payload))
    graph = rdf_document(run_document(*snapshots))
    original = next(graph.objects(None, PROV.wasDerivedFrom))
    evidence_origins = {
        str(graph.value(node, SCHEMA.description))
        for node in graph.objects(original, SCHEMA.additionalProperty)
    }
    assert evidence_origins == {"data_card", "rete_header"}
