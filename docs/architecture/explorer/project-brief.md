# Project brief: Git Metadata Extractor (GME)

Generated 2026-12-02 from the `feat/2026-11-refactor` working tree (HEAD `a88ad41`),
with open-pulse-sources at its locked revision `5b5a68d`. Audience: a new developer
joining the team. Scope: the deployed stack in `tools/deploy/docker-compose.yml`,
the unifier CLI and the ontology toolchain. Out of scope: `git_metadata_extractor/experimental/`,
the removed v1 API and the benchmark tooling.

This brief is the source of the [architecture explorer](index.html). Its model,
`model.js`, sits beside the page and is rebuilt with the c4-model-agentic-plugin.

## Summary

GME is a FastAPI service. It turns a GitHub repository, user or organization URL into
a JSON-LD graph in the Open Pulse Ontology v3 canonical shapes. The graph holds
repositories, people, organizations, memberships, contributions and articles. Portals
such as Imaging Plaza and Open Pulse call it with a bearer token. Each extraction has
two phases. First, per-type agents run, either rule-based or LLM. They draw on GitHub,
GIMIE, scholarly registries and the indices of the open-pulse-sources service. Second,
a fixed chain of stages reconciles, validates, infers, projects and SHACL-checks the
graph. With the substrate enabled, each run is also written to Oxigraph as per-source
named graphs. A separate unifier then merges those graphs into one validated canonical
graph, with RDF-star provenance.

## Assumptions and open questions

- The summary and container list were confirmed by the user, who asked for sources
  to be shown as a container inside the system rather than as a sibling system.
- Production topology is taken from `tools/deploy/docker-compose.yml`. The devcontainer
  stack (`.devcontainer/docker-compose.yml`) is the same set of services with ports published.
- Verified 2026-12-02: the image (`tools/image/Dockerfile`) ships the pinned ontology
  shapes with `ontology/patches/` applied, and the paired-image smoke asserts them.
- Code/comment drift found while tracing (not fixed here):
  - `services/extraction.py:437` says the payload chain ends at `shacl_gate`; it
    continues to `extraction_run` and `substrate_write`.
  - `canonical_projection.py:9` says the projection is off by default; it is on.
  - `settings.py:151` says `resolve_bio_to_ror_llm` runs in hybrid; it is LLM-only (`run.py:324`).

## Vocabulary

| Term | Meaning |
|---|---|
| runtime | `agent_runtime`: `rule_based` (default, LLM-free), `llm`, or `hybrid` (rule-based plus bounded refiners) |
| plan | `PLAN_BY_TYPE`: the agent stages per detected type (repository, user, organization) |
| chain | an ordered list of `Stage`s in `pipeline/run.py`, run by `run_pipeline` |
| intermediate | the v2-shaped graph the stages operate on, before projection |
| canonical | the closed v3 shapes `/v2/extract` returns, and `urn:pulse:graph:canonical` in the store |
| substrate / raw | the open v3 raw shapes, one named graph per platform per run (append-only) |
| unify | merge substrate graphs into canonical under `policies/merge.yaml` dispositions |
| sources | the open-pulse-sources service: index retrieval, extractor operations, snapshots |

## Actors (C4 level 1)

| id | Name | What they do with the system | Evidence |
|---|---|---|---|
| client | API client | Portals and scripts: submit extractions, poll jobs, read the graph store | `README.md`, `git_metadata_extractor/auth.py:13` |
| developer | GME developer | Run the stack, the unifier and the ontology toolchain; debug conformance | `justfile`, `scripts/v2/unify.py`, `docs/architecture/maintenance.md` |

## External systems (C4 level 1)

| id | Name | Why the system talks to it | Direction | Evidence |
|---|---|---|---|---|
| github | GitHub API | Repos, users, orgs, contributors (REST + GraphQL); also through GIMIE | out | `providers/github_provider.py:491`, `tools/gimie-api/main.py` |
| registries | ROR · ORCID · Infoscience | Direct lookups in `direct` source mode | out | `providers/ror_provider.py:175`, `providers/orcid_provider.py:160`, `providers/infoscience.py:31` |
| research | Research data sources | OpenAlex, Zenodo, HF, RenkuLab, SNSF, SWISSUbase, ETHZ RC, OA Monitor, EPFL Graph, `.rete` snapshot hosts | out (mostly from sources) | sources `config/index/*.yaml`, `service/scholar_snapshots.py:123` |
| rcp | EPFL RCP inference | LLM chat for GME agents; embeddings and reranking for sources | out | `agents/llm/model_config.py:50-61`; sources `index/_rcp/embed_client.py:85` |
| web | Public web | Pages fetched by Selenium, DuckDuckGo, package registries, Wikipedia | out | `agents/llm/agent_tools/selenium_fetch.py:76`, `duckduckgo_search.py:17`, `providers/package_registry_provider.py` |
| ontology-upstream | Open Pulse Ontology repo | Source of the pinned TTL (release assets) | in (pulled) | `config/ontology.lock.json`, `scripts/v2/prepare_ontology.py:203` |

## Containers (C4 level 2)

| id | Name | Kind | Technology | Responsibility | Evidence |
|---|---|---|---|---|---|
| api | gme-api | service | Python, FastAPI, uvicorn | `/v2` API, job store, agents, stage chains, projections, SHACL gate | compose `gme-api`, `git_metadata_extractor/app.py` |
| cache | Provider cache | db | SQLite (WAL) | One `responses` table: provider responses, verdicts, pipeline cache, job records | `providers/cache.py:45-52` |
| gimie | gme-gimie-api | service | FastAPI, gimie 0.7.2 | Repository metadata as Turtle | compose `gme-gimie-api`, `tools/gimie-api/main.py:70` |
| sources | gme-sources | service | FastAPI (open-pulse-sources) | Retrieval, extractor operations, snapshots, indexing, MCP | compose `gme-sources`; sources `service/app.py:56` |
| indices | Source indices | db | Qdrant, DuckDB, `.rete` | Vectors, records and local snapshots, owned by sources (single writer) | compose `gme-qdrant`, volume `gme-data` |
| oxigraph | gme-oxigraph | db | Oxigraph 0.4.11 | Substrate named graphs, canonical graph, provenance graph (optional) | compose `gme-oxigraph`, `store/oxigraph.py:57` |
| selenium | gme-selenium | service | Selenium Firefox | Remote browser for link veracity, ORCID activities, SWISSUbase | compose `gme-selenium` |
| unify-cli | Unifier CLI | job | Python | Substrate to canonical graph plus provenance | `scripts/v2/unify.py:150` |
| toolchain | Ontology toolchain | CLI | just, Python, pytest | Prepare, regenerate, check and explain the pinned ontology | `justfile:243-270` |
| ontology | Pinned ontology | files | Turtle, SHACL | the release pinned in `config/ontology.lock.json`, fetched into the ignored `vendor/open-pulse-ontology`, plus `ontology/patches/` | `validation/ontology.py:60-86` |

## Components (C4 level 3)

### api

| id | Name | Responsibility | Evidence |
|---|---|---|---|
| http-api | api/ | Routes, auth, async jobs, graph read endpoints | `api/extract.py:309`, `api/jobs.py:121`, `api/graph.py:145` |
| job-lifecycle | Job lifecycle | `V2ExtractJobStatus` states and transitions | `api_models/contracts.py:190` |
| extraction-svc | services/extraction.py | Transport-independent use case: pipeline cache, chain order, response | `services/extraction.py:97,166` |
| orchestrator | pipeline/orchestrator.py | `PLAN_BY_TYPE`, context gather, root agent then bounded fan-out | `pipeline/orchestrator.py:130,342,649` |
| agents | agents/ | Runtime registry, rule-based and LLM agents, refiners, tools | `agents/registry.py:28` |
| chains | pipeline/run.py | Post-agent stage chains and the stage runner | `pipeline/run.py:172,308,445,747,1217`, `pipeline/runner.py:62` |
| projections | pipeline/stages/ | JSON-LD build, canonical and raw projection, run descriptor | `jsonld_build.py:244`, `canonical_projection.py:435`, `substrate.py:238` |
| mapping | mapping/ | Versioned YAML field mappings and policies, plus fingerprint | `mapping/engine.py:159` |
| providers | providers/ | URL classifier, cache, GitHub, registries, GIMIE and sources clients | `providers/cache.py:55`, `providers/sources_service.py:194` |
| contracts | schema/ + validation/ | JSON Schemas, generated models/context, SHACL loaders and layers | `validation/layers.py:232`, `validation/ontology.py:115` |
| store-client | store/ | Oxigraph HTTP client and safe SPARQL terms | `store/oxigraph.py:57`, `store/terms.py:40` |

### sources (paths in open-pulse-sources)

| id | Name | Responsibility | Evidence |
|---|---|---|---|
| src-retrieval | Retrieval API | `/v2/retrieval/{provider}/{method}`: search, hydrate, lineage | `service/retrieval.py:32` |
| src-extractor | Extractor operations | `/v2/extractor/*`: DuckDB lookups, concepts, ensure-indexed | `service/extractor.py:22` |
| src-indices | Index management | `/v2/indices/*`: ingest jobs, compact, reset, stats | `service/api.py:143` |
| src-pipelines | Index pipelines | upstream client, DuckDB, chunk + embed, Qdrant | `index/<name>/` |
| src-snapshots | Snapshots | `/v2/snapshots/*` (local `.rete`), `/v2/scholar-snapshots/*` (remote) | `service/snapshots.py:32`, `service/scholar_snapshots.py:25` |
| src-mcp | MCP server | Read-only MCP tools at `/mcp/`, same bearer token | `mcp_server/server.py:79` |

### unify-cli

`scripts/v2/unify.py` (entry), `unify/runner.py` (`unify_store` :306, `read_substrate` :118,
`write_canonical` :268), `unify/cluster.py` + `merge.py` + `remap.py`, `unify/policy.py`
(`MergePolicy` :138, reads `mapping/config/policies/merge.yaml`), `unify/provenance.py`
(`write_provenance` :408).

### toolchain

`prepare_ontology.py` (`prepare` :104), `generate_from_ontology.py` (`generate` :468),
`mapping/__main__.py` (`main` :17), ontology tests (`tests/v2/test_unify_policy.py`,
`test_ontology_reader.py`), `canonical_conformance.py` (`main` :233),
`scripts/explain/ontology_page.py` (`build_page` :562).

## Relationships

| From | To | What is carried | Protocol | Evidence |
|---|---|---|---|---|
| client | api | submits extraction, polls job, reads graph | HTTPS + Bearer | `api/extract.py:303`, `api/jobs.py:121`, `api/graph.py:145` |
| api | cache | job records, pipeline cache, provider responses | SQLite | `providers/cache.py:95,109` |
| api | gimie | `GET /gimie/ttl/{repo}` | HTTP | `providers/gimie_api_client.py:56,79` |
| api | sources | retrieval, extractor operations, snapshots, ensure-indexed | HTTP + Bearer | `providers/sources_service.py:335,380` |
| api | oxigraph | N-Quads `POST /store`; `SELECT` for `/v2/graph/*` | HTTP/SPARQL | `store/oxigraph.py:91,122` |
| api | selenium | link-veracity page fetch | WebDriver | `agent_tools/selenium_fetch.py:92` |
| api | github / registries / rcp / web | lookups, chat completions, page fetch | HTTPS | see externals |
| api | ontology | loads canonical/raw shapes (cached per process) | file | `validation/ontology.py:100,115` |
| sources | indices | reads/writes DuckDB + Qdrant; reads local `.rete` | file/HTTP | sources `index/*/storage`, `vector` |
| sources | research / registries / github / rcp | harvest, embed, rerank | HTTPS | sources `config/index/*.yaml` |
| gimie | github | repository metadata | HTTPS | `tools/gimie-api/main.py:30-43` |
| unify-cli | oxigraph | `SELECT` substrate; `DROP` + load canonical; `INSERT DATA` prov | HTTP/SPARQL | `unify/runner.py:126,300`, `unify/provenance.py:361` |
| unify-cli | ontology | canonical shapes before DROP | file | `validation/layers.py:315` |
| toolchain | ontology-upstream | release asset download | HTTPS | `prepare_ontology.py:130-155` |
| toolchain | ontology | applies patches, reads shapes | file | `prepare_ontology.py:182-196` |
| toolchain | api (code) | writes `schema/generated/*` | file (dev time) | `generate_from_ontology.py:468` |

## Data model

The canonical graph centres on `schema:SoftwareSourceCode`. A `schema:Person` reaches
it through `schema:author`, `pulse:owns` and `pulse:Contribution`, and an
`org:Organization` through `pulse:owns`. People join organizations through
`org:Membership`. Identity lives in `pulse:PlatformProfile` and
`pulse:OrganizationProfile`, not in flat handles. `schema:ScholarlyArticle` carries a
`pulse:Deposit`. Every run is described by `pulse:ExtractionRun`, which has one
`pulse:ExtractionOutput` per platform, and each output `prov:used` a
`pulse:SourceSnapshot`.

### Schemas

| id | Name | Kind | Lives in | Defined in |
|---|---|---|---|---|
| canonical | Canonical shapes (v3) | ontology (shacl) | contracts | `vendor/open-pulse-ontology/src/ontology/ontology-shapes-canonical.ttl` |
| run-shapes | Run description shapes | ontology (shacl) | projections | `ontology-shapes-raw.ttl:467,497`, `ontology-shapes-provenance.ttl:23` |
| graphs | Oxigraph named graphs | document | oxigraph | `raw_projection.py:71`, `substrate.py:54`, `unify/runner.py:63`, `unify/provenance.py:73` |
| sqlite | Provider cache | relational | cache | `providers/cache.py:45-52` |
| api-payloads | /v2 payloads | api | http-api | `api_models/contracts.py:72,137,198` |
| strict | Strict JSON Schemas (intermediate) | json-schema | contracts | `schema/json/strict/*.schema.json` |

### Identifiers across stores

- `responses.key` is `sha256(namespace, name, params)` (`cache.py:87-93`). The namespace
  is `pipeline/extract`, `v2-extract-job/record`, `agent/<name>` or a provider name.
- A job's `responses.value` holds a `V2ExtractJob`. Its `result` is the `V2ExtractResponse`
  that the pipeline-cache row stores (without `run_report`).
- `urn:pulse:output:<run>:<platform>` names a substrate graph and is the `@id` of the
  `pulse:ExtractionOutput` in `urn:pulse:run:<run>#meta`. Every raw node's
  `pulse:partOfRun` points at it.
- `run_id` from `_execute` (`services/extraction.py:200`) is embedded in every graph IRI
  and in `extraction_run.@id` (`urn:pulse:run:<run>`).
- Entity `@id`s follow `ORCID > ROR > GitHub > urn:pulse:{uuid}`. Memberships and
  contributions use `{person}__{org|repo}` composites.

## State machines

Job: `pending -> running -> completed | failed | cancelled`, plus `pending -> cancelled`.
`running` gets a heartbeat every 30 s. A running job without a heartbeat for 600 s
becomes `failed` the next time it is read (`api/jobs.py:57-70`).

## Key flows

1. **Extract job end to end**: `POST /v2/extract` → `verify_token` → `classify_github_url` →
   `JobStore.set(PENDING)` → 202 → `_run_extract_job` (RUNNING) → `execute_extraction` →
   pipeline-cache miss → `PLAN_BY_TYPE` (context gather, root agent, fan-out) → reconcile,
   resolver, refinement, output and assembled chains → payload chain (JSON-LD,
   canonical projection, SHACL gate, run descriptor) → cache write → COMPLETED →
   `GET /v2/jobs/{id}`.
2. **Pipeline cache hit**: same entry; `_execute` finds the key (URL, runtime, format,
   flags, mapping fingerprint, hybrid settings…) and returns the stored response with a
   new run id. No agents, no chains, no store write, no auto-ingest.
3. **Hybrid refinement**: rule-based runners (the registry falls back from HYBRID), then
   `refine_with_llm` with a 60 s deadline. It selects at most 12 entities missing
   whitelisted fields and calls typed refiners through `run_refiner_prompt` (at most 4
   requests and 8 tool calls each). Accepted patches are copied back; on timeout the base
   graph is kept and nothing is cached.
4. **Substrate and unification**: `build_substrate` → `_write_substrate` (slice
   validation, report only) → `POST /store`. Later, `unify.py` runs `read_substrate` →
   cluster/merge/remap → `enforce_canonical` before `DROP` → load canonical →
   `write_provenance`. `/v2/graph/*` then reads it.
5. **Debugging a new ontology version**: `prepare_ontology.py --pin <version>` →
   `just ontology-prepare` → `just ontology-models-generate` → `mapping --check` →
   `just test` → `canonical_conformance.py` (raw, canonical, substrate) → an extract with
   `include_run_report` (`shacl_gate` warnings) → `just explain-ontology`.

## Deployment

Docker Compose (`tools/deploy/docker-compose.yml`) on one network `gme`. Only gme-api
(1234) and gme-sources (8080) publish ports; Oxigraph has no auth and is deliberately
not published. Volumes: `gme-api-data` (cache), `gme-data` (indices), `gme-qdrant-storage`,
`gme-oxigraph-storage`. Optional overlay `docker-compose.snapshots.yml` bind-mounts local
`.rete` snapshots into sources.

## Not covered

`experimental/` (terminal-agent PoC), benchmark tooling (`experiments/`, `scripts/v2/batch_extract.sh`),
docs publishing, and the internals of each of the ~30 source indices.
