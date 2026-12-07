# GME operations runbook

GME extracts GitHub metadata and returns a canonical JSON-LD graph. Start with
`rule_based`; enable bounded `hybrid` enrichment when the baseline leaves useful
fields unresolved. The [pipeline guide](v2-pipeline.md) describes the stages and
[API reference](v2-api-reference.md) documents request and response fields.

## Services and storage

| Component | Responsibility | Needed when |
| --- | --- | --- |
| GME API | Extraction, validation, run reports and its SQLite cache | Serving requests |
| GIMIE sidecar | GIMIE collection over HTTP | Using the packaged GIMIE collector |
| Open Pulse sources | Scholarly snapshots, index retrieval, ingestion and embeddings | Snapshot mode or optional retrieval tools |
| Qdrant | Vector storage owned by sources | Configured source indices use vectors |
| Oxigraph | Persisted substrate graphs | `V2_SUBSTRATE_STORE_URL` is configured |
| Selenium | Browser-backed tools | Explicitly enabled tools or full-LLM URL verification |

GME never opens source index files or embeds documents. Index bootstrap,
DuckDB maintenance and ingestion belong to the independent
[open-pulse-sources repository](https://github.com/sdsc-ordes/open-pulse-sources).
The tested pairing is pinned in `config/services/sources.lock.json`;
[the cross-repository contract](cross-repo-contract.md) explains setup and release order.

The entire root `dev/` directory is local-only. `just sources-setup` creates the
independent checkout at `dev/open-pulse-sources`; it is not part of this Git
repository. Maintained instructions live in `docs/`, commands in `scripts/`,
and tests in `tests/`. Extraction data and caches belong under `data/`.

## Start a local stack

Configure `.env` from `.env.example`. Set the API and GitHub credentials;
an LLM credential is needed only for a model-enabled runtime. To build the
sources-enabled stack from the tested local checkouts:

```bash
just sources-setup
just sources-check
docker compose -f tools/deploy/docker-compose.yml --env-file .env up -d --build
```

The Compose file builds local API, sources and GIMIE images. It also includes
optional support services; consult its service and environment settings before
starting a smaller stack. Stop this stack with the same Compose file's `down`
command. Do not use global container-stop commands on a shared development host.

Check `/v2/health`, then submit an extraction with `include_run_report: true`.
A healthy process does not prove that upstream APIs, model capacity or particular
source indices are available. Inspect the returned warnings, retrieval statuses
and validation results as well as the HTTP/job status.

## Choose scholarly sources explicitly

`source_mode: "direct"` uses the ORCID, Infoscience and ROR APIs; GitHub collection
is live in both modes. `V2_SOURCE_MODE=direct` is the default. A configured
`SOURCES_API_URL` can additionally expose optional index retrieval tools in direct
mode; leave it unset for an API-only run.

`source_mode: "snapshot"` uses authenticated sources HTTP endpoints for scholarly
lookups. It never silently falls back to live APIs. Configure the snapshot
registry in sources, not GME. Preserve observed artifact identity and original
dataset lineage in the run report and substrate; see [snapshot sources](snapshot-sources.md).

`V2_INFOSCIENCE_SOURCE_MODE=snapshot` keeps direct mode but reads Infoscience
from its snapshot, for when the live API throttles: over 100 repositories in
December 2026, 47% of live person searches and 87% of organizational-unit
searches failed. Sources needs the Infoscience `.rete` mounted; see
[Read only Infoscience from its snapshot](snapshot-sources.md#read-only-infoscience-from-its-snapshot).

ORCID can use `ORCID_CLIENT_ID` and `ORCID_CLIENT_SECRET` for public-read OAuth.
Infoscience public searches intentionally omit `INFOSCIENCE_TOKEN`; the token
is sent only for explicitly authenticated operations. A token does not grant
permission through a WAF challenge. CAPTCHA, throttle and upstream failures
produce diagnostics and cooldown, while extraction retains the available baseline.
Treat those runs as incomplete enrichment even when they finish successfully.

## Bound model work and concurrency

| Setting | Default | Meaning |
| --- | --- | --- |
| `V2_AGENT_RUNTIME_DEFAULT` | `rule_based` | Deterministic baseline without model calls |
| `V2_HYBRID_TIMEOUT_SECONDS` | `60` | Whole hybrid enrichment budget |
| `V2_HYBRID_MAX_ENTITIES` | `12` | Maximum selected entities |
| `V2_HYBRID_EXTENDED_ENABLED` | `false` | Keep broader discovery and rescue opt-in |
| `V2_LLM_TIMEOUT_SECONDS` | `120` | Timeout for individual LLM calls |

Hybrid starts from the deterministic graph and proposes restricted patches. A
hybrid timeout retains the original baseline and prevents caching it as complete.
Full `llm` mode enables additional stages; use its run report to assess actual
calls and failures. Repository disciplines stay empty without supported evidence.

Measure client concurrency and `V2_MAX_CONCURRENT_AGENTS` together. More parallel
requests can exhaust upstream quotas without improving throughput. GME workers
own extraction processes; sources owns index-query limits and caching. Infoscience
attempts start at least one second apart within each process; pacing shares the
request deadline. Cooldown is also process-local, so several extractors do not
share a global limiter.
Reduce concurrency when source failures increase. The
[benchmark guide](sources-benchmark.md) covers retained trials and comparison limits.

## Cache and provenance

For a fresh measurement, disable `V2_PIPELINE_CACHE_ENABLED` or use the request's
refresh option. Record provider-cache settings too: pipeline and provider caches
have different scopes. A cached result keeps its original run identity and does
not write a new substrate extraction to the store.

`V2_SUBSTRATE_ENABLED=true` returns raw source graphs. Add
`V2_SUBSTRATE_STORE_URL` only when they should also be written to Oxigraph.
Canonical and substrate SHACL results check graph structure, not factual accuracy.
Missing observed authors may legitimately produce a canonical shape warning;
do not invent a Person to hide it. Partial GitHub contributor samples likewise
must remain explicit in warnings and reports.

## GIMIE sidecar

The packaged extractor does not install GIMIE's Python dependency chain. Set
`GIMIE_API_URL` to the sidecar, for example `http://gme-gimie-api:15400` on the
Compose network. The maintained sidecar is built from `tools/gimie-api` with
GIMIE 0.7.2. It requests GitHub using one token; Compose accepts
`GIMIE_ACCESS_TOKEN` for this purpose.

The historical upstream image combined GIMIE 0.6.1 with a 0.7.x application API:
`Project.serialize` failed and an exception serialized as an empty response.
Keep the maintained image and verify actual metadata, not only service health.
The client calls `/gimie/ttl/`; `GIMIE_API_TIMEOUT_SECONDS` bounds its request.
Inside the sidecar, gimie's own GitHub requests get a connect timeout
(`GIMIE_HTTP_CONNECT_TIMEOUT_SECONDS`, default 5), connect retries
(`GIMIE_HTTP_CONNECT_RETRIES`, default 4) and a read timeout
(`GIMIE_HTTP_READ_TIMEOUT_SECONDS`, default 60). Only failed connects are
retried, never reads, so no request is sent twice. The image tag carries a
sidecar revision (`0.7.2-gme.1`); bump it whenever `tools/gimie-api` changes,
because Compose and the dev helper reuse an existing image with the same tag.
An unavailable sidecar must be visible as degraded evidence. For the optional
in-process collector, install the matching GIMIE dependency explicitly.

## Verify changes locally

Use `just test-docker` for the offline V2 suite, `just sources-check` for the
pinned checkout, and `just sources-smoke` for isolated HTTP service contracts.
Live repository/model benchmarks are separate, opt-in work. Record code and image
revisions, source mode, cache policy, concurrency and timeouts with their results.
Never report a snapshot-to-direct switch as a controlled code-only speedup.
