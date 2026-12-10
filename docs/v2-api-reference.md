# V2 API Reference

Every API route is under `/v2`; the interactive OpenAPI UI is at `/docs`. How a
run executes is in [the extraction pipeline](v2-pipeline.md) and the
[architecture explorer](architecture/explorer/index.html).

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/v2/health` | open | Readiness: `status`, per-component `components`, `version`, `github_rate_limit` |
| `GET` | `/v2/extract/{full_path}` | token | Synchronous extraction |
| `POST` | `/v2/extract` | token | Submit an extraction job (`202`) |
| `GET` | `/v2/jobs/{job_id}` | token | Full job record, including the result |
| `POST` | `/v2/jobs/{job_id}/cancel` | token | Cancel a pending or running job |
| `GET` | `/v2/crawl/{job_id}` | token | Compact job status without the result graph |
| `POST` | `/v2/cache/clear` | token | Clear every entry of the shared provider cache |
| `GET` | `/v2/graph/status` | token | What the graph store holds |
| `GET` | `/v2/graph/entity` | token | One entity from `graph:canonical` |
| `GET` | `/v2/graph/provenance` | token | Why each contested value was chosen, and which values were withdrawn |

## Authentication

Protected routes need `Authorization: Bearer <API_TOKEN>`, matching the
server's `API_TOKEN` (generate with
`python -c "import secrets; print(secrets.token_urlsafe(32))"`). The comparison
is constant-time (`verify_token` in `git_metadata_extractor/auth.py`). Besides
`/v2/health`, `/`, `/docs`, `/openapi.json` and `/redoc` are open.

| Condition | Status |
| --- | --- |
| `API_TOKEN` unset on the server | `503`; fails closed, no dev bypass |
| Header missing or token wrong | `401` with `WWW-Authenticate: Bearer` |
| Valid token | the route's normal response |

## Rate limiting

Off by default. A positive `V2_RATE_LIMIT_PER_MINUTE` caps requests per client
(bearer token, else IP) on `POST /v2/extract` and `GET /v2/extract/{full_path}`;
excess requests get `429` with `Retry-After`. The fixed 60 s window is held in
memory per worker, so N gunicorn workers allow about N times the limit.

## Extraction

### Parameters

`GET` takes the source in the path and the rest as query parameters; `POST`
takes them all in a JSON body.

| Parameter | Values | Default | Notes |
| --- | --- | --- | --- |
| `source_url` | GitHub repository, user or organization URL or handle | required | `{full_path}` on `GET` |
| `output_format` | `jsonld`, `json` | `jsonld` | See [Response](#response) |
| `agent_runtime` | `rule_based`, `hybrid`, `llm` | `V2_AGENT_RUNTIME_DEFAULT` | See below |
| `source_mode` | `direct`, `snapshot` | `V2_SOURCE_MODE` | `snapshot` reads scholarly data through the sources service (requires `SOURCES_API_URL`); GitHub stays live. See [snapshot sources](snapshot-sources.md) |
| `include_context_summary` | bool | `false` | Adds `context_summary_markdown` when a summary was compiled |
| `include_run_report` | bool | `false` | Adds the [run report](#optional-run-report) |
| `include_internal_fields` | bool | `false` | Keeps `_`-prefixed internal fields; validation is unchanged |
| `model_override` | `provider`, `model`, `base_url`, `api_key_env` | none | `POST` only; honoured only with `V2_ALLOW_REQUEST_MODEL_OVERRIDE` |
| `refresh` | bool | `false` | `POST` only; skips the pipeline-cache read and re-fetches providers, then overwrites the stale entries |

| `agent_runtime` | What runs |
| --- | --- |
| `rule_based` | Deterministic generators; no runtime-gated LLM stage |
| `hybrid` | Rule-based generators plus the bounded `refine_with_llm` stage (`V2_HYBRID_REFINER_ENABLED`); the other LLM stages stay off |
| `llm` | LLM agents plus LLM-only stages such as `llm_dedup`, `org_relationships`, `link_veracity` (on unless `V2_LINK_VERACITY_ENABLED=false`; skipped in snapshot mode) and `llm_critic` (off unless `V2_APPLY_CRITIC_PRUNING=true`) |

The opt-in `concept_tagging` stage can call a model in any runtime when its
backend is `llm`. For a repository, GitHub traversal is direct (the repository,
its owner and its contributors, without expanding owners' repository lists);
ORCID, ROR and Infoscience enrichment still apply. All stages and gates are in
[the extraction pipeline](v2-pipeline.md).

### Synchronous: `GET /v2/extract/{full_path}`

```bash
curl -s -H "Authorization: Bearer $API_TOKEN" \
  "http://localhost:1234/v2/extract/github.com/octocat/Hello-World?agent_runtime=rule_based" | jq
```

### Asynchronous: `POST /v2/extract`, then poll

An unsupported URL fails at once with `422` and creates no job; otherwise the
pipeline runs in the background.

```bash
curl -s -X POST "http://localhost:1234/v2/extract" \
  -H "Authorization: Bearer $API_TOKEN" -H "Content-Type: application/json" \
  -d '{"source_url": "github.com/octocat/Hello-World", "agent_runtime": "hybrid"}'
# 202 {"job_id": "5d2b…", "status": "pending", "status_url": "/v2/jobs/5d2b…", "submitted_at": "…"}

curl -s -H "Authorization: Bearer $API_TOKEN" "http://localhost:1234/v2/jobs/5d2b…" | jq
```

| Job field | Content |
| --- | --- |
| `job_id`, `status` | `pending`, `running`, `completed`, `failed` or `cancelled` |
| `request` | The submitted body, with `source_url` normalized and `source_mode` resolved |
| `submitted_at`, `started_at`, `completed_at`, `last_heartbeat_at` | Lifecycle timestamps |
| `result` | When `completed`: the same body `GET /v2/extract/{full_path}` returns |
| `error` | When `failed`: the error body described under [Errors](#errors) |

- `GET /v2/crawl/{job_id}` returns the lifecycle fields, `error`, `source_url`
  and `result_url`. `POST /v2/jobs/{job_id}/cancel` marks a pending or running
  job `cancelled` and returns a finished one unchanged.
- A `running` job with no heartbeat for 10 minutes is marked `failed`
  (orphaned worker) on its next read.
- Jobs are stored in the provider cache (namespace `v2-extract-job`) and expire
  with its TTL; `V2_PROVIDER_CACHE_ENABLED=false` disables them and
  `POST /v2/cache/clear` deletes them.

### Response

| Field | Content |
| --- | --- |
| `source_url`, `detected_type`, `output_format`, `source_mode` | The resolved request; `detected_type` is `repository`, `user` or `organization` |
| `output` | `jsonld`: `@context`, `@graph` (v3 canonical shapes unless `V2_CANONICAL_OUTPUT_ENABLED=false`), `excluded_entities` when any. `json`: `root_entity`, `related_entities`, `excluded_entities`, `entities_by_type` (`repositories`, `persons`, `organizations`, `articles`, `memberships`, `contributions`) |
| `warnings`, `stats` | Fail-open warnings; `entities_count`, `triples_count`, `run_id`, `duration_ms`, `stages_completed` |
| `extraction_run` | The run as a `pulse:ExtractionRun` plus its `prov:SoftwareAgent` |
| `provenance` | Field assertions, agent/model executions and retrieval activities |
| `substrate` | The raw layer as named graphs; only with `V2_SUBSTRATE_ENABLED=true` |
| `context_summary_markdown`, `run_report`, `execution_profile` | Present only when requested or selected |

### Errors

Extraction and job errors carry `error_type` (`unsupported_url`,
`validation_error`, `provider_error`, `pipeline_error`, `not_found`), `detail`
and optionally `source_url`, `detected_path_kind`, `errors[]`, `run_report`.
Auth, rate-limit and FastAPI request-validation errors are `{"detail": ...}`.

| Status | When |
| --- | --- |
| `400` | `/v2/graph/*`: an IRI that RDF does not allow |
| `401` | Missing or wrong bearer token |
| `404` | Unknown or expired job id; entity absent from `graph:canonical` |
| `422` | Unsupported URL or invalid request |
| `429` | Rate limit exceeded |
| `500` / `502` | `GET` extraction: `pipeline_error` / `provider_error` (a job records these as `failed`) |
| `503` | `API_TOKEN` unset; job store or provider cache disabled; no graph store configured (or, for `/v2/graph/status`, unreachable) |

## Optional run report

`include_run_report=true` adds a versioned `run_report` beside `output`
(`result.run_report` on a completed job; a typed failure after the run starts
can carry `error.run_report`). It records what was observed across both
sequencers; `stats.stages_completed` remains a compatibility summary.

| Field | Meaning |
| --- | --- |
| `request_run_id`, `output_run_id`, `runtime`, `status` | Current run, the run that produced the returned graph, and `completed`, `failed` or `cache_hit` |
| `stages` | Observed order, repeats, completed/partial/skipped/failed/cancelled outcomes, timing, activity links; `changes` gives entity counts and changed property names, without values |
| `activities` | Agent/model/mapping metadata, parent links, cache/history flags and available usage |
| `retrievals` | Service, outcome, owning activity, cache/history flags and source URLs without credentials, query strings or fragments |
| `validations` | Strict entity, output SHACL and optional substrate SHACL outcomes |
| `usage` | Known model-call, token, request and tool-call totals, with `complete` and missing-usage counts |
| `attribution`, `limitations` | Citation and matching-claim counts, and what the observations cannot establish |

- The flag bypasses no cache. A pipeline-cache hit gets a fresh report with
  `status=cache_hit`, the original `output_run_id`, no current stages or
  activities and zero new model usage. The pipeline cache stores no report.
- Reports omit prompts, provider response bodies, raw query arguments and
  exception messages. `usage` with `complete=false` is a known subtotal. Errors
  before execution, unexpected framework errors and cancelled jobs get none.
- Local callers pass `include_run_report=True` to `ExtractionOptions` or
  `run_profile`; the profile fingerprint is unchanged.

## Graph store queries

The `/v2/graph/*` routes read the store the substrate writer and the unifier
fill. Without `V2_SUBSTRATE_STORE_URL` they answer `503`, not `404`.

| Route | Parameters | Returns |
| --- | --- | --- |
| `GET /v2/graph/status` | none | `store_url`, `named_graphs`, `triples`, `canonical_triples`, `provenance_triples`, `extraction_runs`, `canonical_entities_by_type` |
| `GET /v2/graph/entity` | `iri` | The entity as JSON-LD (`@context`, `@graph`), in the shape `/v2/extract` returns |
| `GET /v2/graph/provenance` | `subject`, optional `property` (compact or full IRI) | `subject`, `records[]`, `same_as[]` |

```bash
curl -s -H "Authorization: Bearer $API_TOKEN" --get \
  --data-urlencode "iri=https://orcid.org/0000-0002-1825-0097" \
  "http://localhost:1234/v2/graph/entity" | jq
```

A provenance record gives the property, the chosen value, the
`pulse:ExtractionOutput` and run it came from, the selection rule and the
observation counters, as a flat list (`graph:prov` holds RDF-star triples).
A withdrawn value, one a newer answer from the same source stopped asserting,
also appears: it has `withdrawn_at` and `withdrawn_by` (the run that withdrew
it) instead of a selection rule, and its `run` is the last run that asserted
it. Empty `records` means no value was contested or withdrawn; `same_as` lists
`pulse:samePersonAs` and `pulse:sameOrganizationAs` links. No endpoint accepts
a SPARQL string: queries are fixed text, and IRIs that RDF forbids are refused.

## V2 environment variables

Service-level settings; pipeline stage flags (link veracity, critic,
concurrency, canonical output, substrate validation) are in
[the extraction pipeline](v2-pipeline.md).

| Variable | Default | Notes |
| --- | --- | --- |
| `API_TOKEN` | unset | Bearer token for protected routes; unset gives `503`. See [Authentication](#authentication) |
| `V2_RATE_LIMIT_PER_MINUTE` | unset (off) | See [Rate limiting](#rate-limiting) |
| `V2_AGENT_RUNTIME_DEFAULT` | `rule_based` | Runtime when a request omits `agent_runtime` |
| `V2_SOURCE_MODE` | `direct` | Source mode when a request omits `source_mode` |
| `V2_INFOSCIENCE_SOURCE_MODE` | `direct` | `snapshot` reads Infoscience alone from its snapshot in direct mode; see [snapshot sources](snapshot-sources.md#read-only-infoscience-from-its-snapshot) |
| `V2_USE_MOCK_PROVIDERS` | `true` | Mock GitHub/ORCID/Infoscience/ROR providers; set `false` for live data |
| `V2_ALLOW_REQUEST_MODEL_OVERRIDE` | unset (off) | Honour `model_override` in `POST` bodies |
| `V2_SUBSTRATE_ENABLED` | `false` | Return the raw layer as `substrate` |
| `V2_SUBSTRATE_STORE_URL` | unset | Oxigraph root the substrate is written to and `/v2/graph/*` reads |
| `V2_PROVIDER_CACHE_PATH` | `.cache/v2/providers.db` | SQLite file for provider, verdict and pipeline caches and job records |
| `V2_PROVIDER_CACHE_TTL_DAYS` | `30` | Cache and job-record TTL |
| `V2_PROVIDER_CACHE_ENABLED` | `true` | `false` makes lookups fresh and disables the job store |
| `V2_PIPELINE_CACHE_ENABLED` | `true` | `false` re-runs the full pipeline on every extraction |
| `SOURCES_API_URL`, `SOURCES_API_TOKEN` | unset | The open-pulse-sources service behind the retrieval tools; the token is required with the URL |
| `V2_<PROVIDER>_RAG_ENABLED` | `true` | Per-provider retrieval toggle, e.g. `ORCID`, `ROR`, `INFOSCIENCE`, `OPENALEX`, `ZENODO`; see [RAG tools](v2-rag-tools.md) |
| `GME_GITHUB_TOKEN` | unset | GitHub token for live providers; `/v2/health` reports `github_token` degraded without it |
| `RCP_TOKEN` / `OPENAI_API_KEY` / `OPENROUTER_API_KEY` | unset | LLM credentials for the `llm` and `hybrid` runtimes |
| `SELENIUM_REMOTE_URL` | unset | Enables Selenium fetching for link veracity and agent tools |
| `GIMIE_API_URL` | unset | GIMIE sidecar, e.g. `http://gme-gimie-api:15400`. Unset falls back to in-process GIMIE, which the image does not install. See [the runbook](OPERATIONS_RUNBOOK.md) |
| `GIMIE_API_TIMEOUT_SECONDS` | `180` | Sidecar request timeout |
| `V2_QUERY_LOG_DIR` | `logs/v2_queries` | Per-request external-query log directory |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |

The full list is in `.env.example`.
