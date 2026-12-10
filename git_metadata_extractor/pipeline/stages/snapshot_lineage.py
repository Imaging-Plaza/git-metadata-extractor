"""RDF lineage for the materialization read and the original dataset it derives from.

The file's format, engine and HTTP validators, and the evidence behind an
export's version and date, have no ontology property: the run report's
`source_snapshots` keeps them, and the graph keeps only what the ontology names.
"""

from __future__ import annotations

import json
from hashlib import sha256
from typing import TYPE_CHECKING

from git_metadata_extractor.providers.sources_service import current_source_snapshots

if TYPE_CHECKING:
    from git_metadata_extractor.providers.snapshot_metadata import SnapshotDescriptor


def snapshot_iri(snapshot: SnapshotDescriptor) -> str:
    identity = json.dumps(snapshot.identity_key(), separators=(",", ":"))
    return "urn:pulse:snapshot:rete:" + sha256(identity.encode()).hexdigest()


def snapshot_lineage(snapshot: SnapshotDescriptor) -> list[dict]:
    root = {
        "@id": snapshot_iri(snapshot), "@type": "pulse:SourceSnapshot",
        "schema:name": snapshot.catalog_id or snapshot.id,
        "schema:softwareVersion": snapshot.version,
    }
    nodes = [root]
    if snapshot.rete:
        root["schema:url"] = {"@id": snapshot.rete.url}
        if snapshot.rete.built_at:
            root["prov:generatedAtTime"] = {
                "@value": snapshot.rete.built_at,
                "@type": "http://www.w3.org/2001/XMLSchema#dateTime",
            }
    for upstream in snapshot.upstream:
        identity = json.dumps([upstream.url or upstream.id, upstream.version, upstream.date])
        iri = "urn:pulse:upstream:" + sha256(identity.encode()).hexdigest()
        node = {"@id": iri, "@type": "prov:Entity", "schema:name": upstream.title or upstream.id}
        if upstream.url:
            node["schema:url"] = {"@id": upstream.url}
        if upstream.version:
            node["schema:version"] = upstream.version
        if upstream.date:
            # An as-of/export date is not necessarily a publication date.
            node["http://purl.org/dc/terms/date"] = upstream.date
        root.setdefault("prov:wasDerivedFrom", []).append({"@id": iri})
        nodes.append(node)
    return nodes


def observed_snapshot_lineage() -> list[dict]:
    nodes = {}
    for snapshot in current_source_snapshots():
        if snapshot.catalog_id or snapshot.upstream:
            for node in snapshot_lineage(snapshot):
                previous = nodes.setdefault(node["@id"], {})
                for key, value in node.items():
                    if key in previous and previous[key] != value:
                        old = previous[key] if isinstance(previous[key], list) else [previous[key]]
                        incoming = value if isinstance(value, list) else [value]
                        previous[key] = [*old, *(item for item in incoming if item not in old)]
                    else:
                        previous[key] = value
    return list(nodes.values())
