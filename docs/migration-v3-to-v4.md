# Migration Guide: 3.x to 4.0

4.0.0 keeps the `/v2` paths and request bodies. It does change three things a
consumer or an operator relies on:

1. the graph that `/v2/extract` returns,
2. the default runtime,
3. how the extractor reaches the source indices.

Everything else in the release is additive and off by default.

## Who has to act

| You… | Read |
|---|---|
| parse the `output` graph of `/v2/extract` | [The output graph](#the-output-graph) |
| call `/v2/extract` without `agent_runtime` and expect LLM output | [The default runtime](#the-default-runtime) |
| deploy the service | [Deployment](#deployment) |

## The output graph

`output` now follows the **Open Pulse v3 canonical shapes** from the ontology
pinned in `vendor/open-pulse-ontology`. Its `@context` is generated from those
shapes.

| 3.x (v2-shaped) | 4.0 (v3 canonical) |
|---|---|
| `pulse:githubUsername` on a Person | `pulse:hasProfile` → `pulse:PlatformProfile` with `pulse:platform` and `pulse:platformUsername` |
| GitHub handle on an Organization | `pulse:hasOrganizationProfile` → `pulse:OrganizationProfile` |
| `pulse:githubRepoStars` / `pulse:githubRepoForks` | `pulse:repositoryStars` / `pulse:repositoryForks` |
| repository identified by its URL only | also `pulse:platform` and `pulse:repositoryHandle` (`owner/name`) |
| `pulse:orcidIdentifier` as a URL | bare: `0000-0002-1825-0097` |
| `pulse:doi` as a URL | bare: `10.1234/abcd` |
| `pulse:ror` | unchanged: still a URL |
| `schema:datePublished` on an article | on the article's `pulse:Deposit` |

Profiles are what let a person's GitHub and ORCID identities be linked without
merging them into one record.

**No longer in `output`:**
- follower counts,
- biographies,
- locations,
- avatars,
- a person's homepage.

They are raw facts about a platform profile, so they belong to the raw layer.
Set `V2_SUBSTRATE_ENABLED=true` and read them from the `substrate` field (one
named graph per source).

**No catch-all discipline.** A repository with no domain signal has no
`pulse:discipline`. 3.x filled in `wd:Q428691` (computer engineering).

**New beside `output`:**
- `extraction_run`: the run as a `pulse:ExtractionRun` with its
  `prov:SoftwareAgent`.
- `run_report`, with `include_run_report=true`.
- `substrate`, with `V2_SUBSTRATE_ENABLED=true`.

**To keep the 3.x shape for now,** set `V2_CANONICAL_OUTPUT_ENABLED=false` on
the server. That returns the v2-shaped graph without a redeploy. Treat it as a
bridge: the canonical shapes are the contract from 4.0 on.

## The default runtime

`V2_AGENT_RUNTIME_DEFAULT` now defaults to `rule_based`, so a request without
`agent_runtime` runs no LLM. To restore the 3.x behaviour:
- send `"agent_runtime": "llm"` per request, or
- set `V2_AGENT_RUNTIME_DEFAULT=llm` on the server.

`hybrid` runs the deterministic generators, then a bounded refinement:
- at most `V2_HYBRID_MAX_ENTITIES` entities (default 12),
- within `V2_HYBRID_TIMEOUT_SECONDS` (default 60),
- extended passes only with `V2_HYBRID_EXTENDED_ENABLED=true`.

A refinement that times out returns the unrefined graph, and that response is
not cached.

## Deployment

**Sources is a separate service.** In 3.x the extractor installed
`open-pulse-sources` as a Python package. In 4.0 it calls the sources service
over authenticated HTTP. On the extractor, set:

| Variable | Value |
|---|---|
| `SOURCES_API_URL` | the sources service, e.g. `http://gme-sources:8080` |
| `SOURCES_API_TOKEN` | the bearer token sources expects |
| `SOURCES_API_TIMEOUT_SECONDS` | optional |

If sources is missing or unreachable, retrieval is explicitly unavailable,
with a warning in the response. The extractor never falls back to opening
index files itself.

4.0.0 pairs with open-pulse-sources **0.2.0**. 0.1.2 lacks the routes the
extractor calls. The exact sources commit this release was tested against is
recorded in `config/services/sources.lock.json`.

**Images and volumes.** `tools/deploy/docker-compose.yml` runs `gme-api`,
`gme-sources`, `gme-gimie-api`, `gme-qdrant`, optional `gme-selenium`, and the
new optional `gme-oxigraph`.

- Pin both images explicitly with `GME_IMAGE` and `SOURCES_IMAGE`.
- The extractor writes its caches to its own `gme-api-data` volume. Only
  sources mounts the index volume, and it runs one writer worker.
- `gme-oxigraph` is not port-published: Oxigraph has no authentication and its
  `/store` is writable.

See [Cross-Repo Contract](cross-repo-contract.md) for the release order and the
connection settings.

## New, optional, off by default

| Feature | Enable with | Docs |
|---|---|---|
| raw substrate layer in the response | `V2_SUBSTRATE_ENABLED=true` | [V2 Extract Pipeline](v2-pipeline.md) |
| writing the substrate to Oxigraph | also `V2_SUBSTRATE_STORE_URL` | [V2 Extract Pipeline](v2-pipeline.md) |
| `/v2/graph/status`, `/entity`, `/provenance` | a configured store; 503 otherwise | [V2 API Reference](v2-api-reference.md) |
| unifying the store into one canonical graph | `python scripts/v2/unify.py <store>` | [Architecture Overview](architecture/overview.md) |
| run report | `include_run_report=true` per request | [V2 API Reference](v2-api-reference.md#optional-run-report) |
| scholarly snapshots instead of live APIs | `source_mode=snapshot`, or `V2_SOURCE_MODE` | [Direct Sources and Snapshots](snapshot-sources.md) |

## Removed

- **`V2_HF_PAPERS_RAG_AUTO_INGEST`** and its hook. The hook could never fire.
- **Python APIs whose only callers were tests.** The CHANGELOG lists them.
  None was part of the HTTP API.
