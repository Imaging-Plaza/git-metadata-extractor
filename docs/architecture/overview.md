# Architecture Overview

Git Metadata Extractor (GME) is a FastAPI service that turns a GitHub
repository, user or organization URL into a JSON-LD graph in the Open Pulse
Ontology v3 canonical shapes. Rule-based or LLM agents gather evidence from
GitHub, GIMIE, scholarly registries and the open-pulse-sources indices, then a
fixed chain of stages reconciles, validates, projects and SHACL-checks the
graph. Optionally, each run is also stored per source, and a separate unifier
merges those records into one canonical graph with provenance.

**[Open the interactive architecture explorer](explorer/index.html)**: C4
levels from system context down to code with file links, five flows to step
through (extract job, pipeline cache hit, hybrid refinement, substrate and
unification, debugging a new ontology version), and the data model each step
reads or writes.

This page keeps only the orientation. For the rest:

- Stage by stage: [V2 Extract Pipeline](../v2-pipeline.md)
- Endpoints, auth and the [run report](../v2-api-reference.md#optional-run-report): [V2 API Reference](../v2-api-reference.md)
- The sources boundary: [Cross-Repo Contract](../cross-repo-contract.md)
- Changing mappings or the ontology: [Mapping and Ontology Maintenance](maintenance.md)

---

## Deployment units

The services run from `tools/deploy/docker-compose.yml` on one network, `gme`.
Only `gme-api` (1234) and `gme-sources` (8080) publish ports.

| Unit | What it is | Technology | How it talks |
|---|---|---|---|
| `gme-api` | The `/v2` API: jobs, agents, stage chains, projections, SHACL gate | Python, FastAPI on gunicorn with uvicorn workers; SQLite provider cache (WAL) in `gme-api-data` | HTTP to the units below; HTTPS to GitHub, registries and LLM providers |
| `gme-gimie-api` | Required sidecar: repository metadata as Turtle | FastAPI, gimie 0.7.2 | `GET /gimie/ttl/{repo}` from `gme-api`; reads GitHub |
| `gme-sources` | open-pulse-sources: retrieval, extractor operations, snapshots, indexing, read-only MCP | FastAPI, one writer worker; DuckDB indices in `gme-data` | HTTP + bearer from `gme-api`; reads and writes Qdrant |
| `gme-qdrant` | Vector store for the RAG indices | Qdrant | Used by `gme-sources` only |
| `gme-oxigraph` | Optional store for the substrate, canonical and provenance graphs | Oxigraph 0.4.11 | N-Quads `POST /store` and SPARQL from `gme-api` and the unifier; no auth, so never published |
| `gme-selenium` | Optional remote browser: link veracity, SWISSUbase and ORCID ingest | Selenium standalone Firefox | WebDriver from `gme-api` and `gme-sources` |
| Unifier CLI | `scripts/v2/unify.py`: substrate to canonical graph plus provenance | Python | SPARQL to `gme-oxigraph`; a script, not a Compose service |

The extractor never installs the sources library or opens index files; missing
sources means explicitly unavailable retrieval, never a local fallback.

---

## Layers: substrate, canonical, provenance

| Layer | Where it lives | Shapes | On violation |
|---|---|---|---|
| Substrate (raw) | `substrate` in the response with `V2_SUBSTRATE_ENABLED`; in Oxigraph, one append-only graph per platform per run, `urn:pulse:output:<run>:<platform>` | `ontology-shapes-raw.ttl`, one slice at a time | Reports, never refuses |
| Canonical | `output` in the response by default; in Oxigraph, `urn:pulse:graph:canonical`, rebuilt by every unifier pass | `ontology-shapes-canonical.ttl` | The unifier refuses to publish; the request-time `shacl_gate` only warns |
| Provenance | `urn:pulse:graph:prov`: RDF-star notes on contested unifier choices, plus identity links | None: SHACL cannot target quoted triples | Not validated |

The substrate records what each source said and is never rewritten. Canonical
is a pure function of it, validated before the previous graph is dropped.

**[Open the interactive ontology](ontology/index.html)**: every
class each layer validates, drawn as a diagram, with each shape's properties,
cardinalities and value types, the unifier's merge rule per property, and the
enumerations. It is generated from the pinned ontology and its patches.

---

## Source-to-ontology mappings

The deterministic path is **source records → prepared facts → agent payloads →
reconciled intermediate graph → raw/canonical projections**. Providers fetch
records, normalize identifiers and dates and match people or organizations.
YAML under `git_metadata_extractor/mapping/config/` maps those facts into
ontology fields. Python still builds relationships and runs reconciliation,
inference and validation; YAML does not replace LLM prompts or change stage order.

| Directory | Holds |
|---|---|
| `github/`, `orcid/`, `ror/`, `infoscience/` | Source enrichment fields |
| `agent/` | The six rule-based entity payloads |
| `raw/`, `canonical/` | Projection fields. Both read the same intermediate; raw runs first so canonical cannot discard source facts |
| `policies/` | `ontology.yaml` (routing, source attribution), `extraction.yaml` (classification), `merge.yaml` (unifier identity and merge) |

Pydantic validates the configuration, and target names are checked against
generated models: agent models from the agent JSON Schemas, raw/canonical
models from the pinned ontology. Strict JSON Schema and SHACL still check actual
output, because a valid field name does not prove a value's meaning. The
mapping fingerprint is part of the pipeline and verdict cache keys and is
recorded in the response's `provenance` evidence graph, never on canonical
entities. Restart after edits: configuration is cached per process.

```bash
python -m git_metadata_extractor.mapping            # inventory
python -m git_metadata_extractor.mapping --check    # validate
python -m git_metadata_extractor.mapping --schema   # editor schema
```

The [mapping editing guide](https://github.com/Imaging-Plaza/git-metadata-extractor/blob/main/git_metadata_extractor/mapping/config/README.txt)
is the detailed reference for syntax, policy ownership and adding a source.

---

## Updating the explorer

The page is generated from `explorer/model.js`, built from the
[project brief](explorer/project-brief.md) with the
[c4-model-agentic-plugin](https://github.com/caviri/c4-model-agentic-plugin).
`python scripts/docs/architecture_explorer.py status` lists what drifted; the
`gme-update-architecture` Claude Code skill runs the relink, build and verify workflow.
