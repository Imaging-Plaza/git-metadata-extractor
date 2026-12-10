# Choose direct sources or snapshots

Set `source_mode` per extraction to choose where scholarly enrichment reads its
data. The default, `direct`, preserves the existing provider setup, including
the sources service's configured indices. `snapshot` uses read-only local
[Rete](https://github.com/caviri/rete) files and cataloged remote snapshots through **open-pulse-sources**.
GitHub repository and account collection remains live in either mode.

```mermaid
flowchart LR
    Request[Extraction request] --> GME[Git Metadata Extractor]
    GME --> GH[GitHub]
    GME -->|source_mode=direct| Providers[Existing providers and sources indices]
    GME -->|source_mode=snapshot| Sources[Sources snapshot API]
    Sources --> Rete[Rete CLI]
    Rete --> Files[Read-only local snapshots]
    Rete --> Remote[Cataloged R2 and Hugging Face snapshots]
```

GME contains HTTP adapters, not Rete or database files. Sources owns the query
mappings, input validation, authentication and bounded query processes. Local
provider mappings remain available. Snapshot-mode agents also receive the
four scholarly catalog tools described below; remote files are queried through
HTTP byte ranges without copying the full datasets into the extractor.

## Make an extraction

For `GET /v2/extract`, add `source_mode=snapshot` alongside the existing URL and
runtime query parameters. For `POST /v2/extract`, include the field in the job body:

```json
{
  "source_url": "https://github.com/sdsc-ordes/gimie",
  "agent_runtime": "rule_based",
  "source_mode": "snapshot",
  "include_run_report": true
}
```

Use `source_mode=direct` to select the existing providers. Omit the field to use
`V2_SOURCE_MODE`, which defaults to `direct`. The mode is fixed when an async job
is submitted. Invalid values return HTTP 422. Concurrent requests can use
different modes without changing process environment variables.

Snapshot mode is strict: an unmapped lookup or unavailable file produces a
warning and no live scholarly fallback. Web search, Selenium fetching, live
OpenAlex DOI discovery, Wikipedia tagging and package-registry discovery are
disabled. LLM/hybrid reasoning remains available, but snapshot mode does not
turn model-generated claims into verified database facts. Link verification is
skipped without pruning links that could not be checked.

## Read only Infoscience from its snapshot

`V2_INFOSCIENCE_SOURCE_MODE=snapshot` keeps an extraction in direct mode, with
live ROR and ORCID, web search and link checks, but reads Infoscience from its
snapshot. Use it when the live Infoscience API throttles. On 2026-12-02, over
100 repositories, 1,011 of 2,173 live person searches and 2,054 of 2,368
organizational-unit searches failed. The 2026-07-18 snapshot answered all 213
person searches replayed against it, with a median of 0.8 s each.

- **Strict for Infoscience.** As in snapshot mode, nothing falls back to the
  live API: an unavailable snapshot or an answer without a dataset identity
  becomes a warning and keeps the run out of the pipeline cache. Without
  `SOURCES_API_URL`, building the providers fails.
- **Sources needs the file.** Mount the Infoscience `.rete` (1.42 GB for the
  2026-07-18 export) with the overlay below and keep its `infoscience` entry
  in the registry. Sources answers these lookups from local files only.
- **The data is as old as the export.** People and publications added since
  the export date are missing until the file is rebuilt.
- **Name order.** The snapshot matches the whole query inside the stored
  title, and Infoscience stores 22,653 of its 22,662 people as "Last, First".
  The adapter therefore searches a person both as given and as "Last, First",
  and merges the answers. Of the 63 people live search found over the 100
  repositories, the name as given finds 24 and both orders find 54. A name
  stored with its particle first, such as "van Beethoven, Ludwig", is still
  found only through the name as given.
- **Reporting.** Responses keep `source_mode: direct`. The run report's
  `source_snapshots` lists the Infoscience snapshot, and the substrate's
  Infoscience output cites it as its `pulse:SourceSnapshot`. Pipeline cache
  keys include the snapshot manifest fingerprint, and LLM verdict caching is
  off, as in snapshot mode.

The setting applies to the whole process, not per request. In snapshot mode
every scholarly source already comes from snapshots, so the setting has no
effect there.

## Configure sources in Docker

Build the paired sources checkout from `config/services/sources.lock.json`.
Its image includes the pinned Rete CLI. Copy its `config/snapshots.yaml` to an
operator-owned location, and update the file paths and export versions. Paths
must be container paths under the read-only mount; don't copy index files into
GME or send paths/SPARQL in extraction requests.

```bash
export SNAPSHOT_DATA_DIR=/path/to/existing/rete/files
export SNAPSHOT_REGISTRY_FILE=/path/to/local-snapshots.yaml
docker compose --env-file .env \
  -f tools/deploy/docker-compose.yml \
  -f tools/deploy/docker-compose.snapshots.yml up -d --build
```

On Windows, use absolute host paths such as `D:/pro/rete/data` in the environment
variables. Set each registry `path` relative to the mount root, for example
`/snapshots/epfl-infoscience/epfl-infoscience.rete`. The override refuses to create
missing host directories. Only sources receives these mounts.

The snapshot endpoints use the same Bearer token as the sources API:

- `GET /v2/snapshots/manifest`: available datasets, supported operations and cache fingerprint.
- `POST /v2/snapshots/{provider}/{method}`: typed provider arguments, normalized results and dataset identities.

See [the sources snapshot guide](https://github.com/sdsc-ordes/open-pulse-sources/blob/feat/2026-11-refactor/docs/snapshots.md)
for registry editing and query limits. The implementation is local until that
branch is published; the same guide is in `dev/open-pulse-sources/docs/snapshots.md`.

## Mapped local provider coverage

| Source | Supported lookups | Limits |
| --- | --- | --- |
| ROR | Organization by ROR ID; name search; lexical ROR RAG search | RAG search is worldwide, without filters or reranking |
| ORCID | Person by ORCID iD; exact name search | Solr-style queries are unsupported; broad searches may time out on large files |
| Infoscience | People, organizational units and publications by text | Depends on fields present in the local export |
| Other sources / extractor operations | No mappings initially | Explicit unsupported result; no silent live fallback |

Add query mappings in the sources YAML registry. New input contracts or result
shapes also need a sources adapter and tests; the extractor's ontology mappings
remain separate from these retrieval mappings.

## Compare and inspect

Benchmark profiles accept `source_mode: snapshot`. The benchmark CLI can
override all selected profiles with `--source-mode snapshot` or
`--source-mode direct`; use separate output directories for the comparison.
`--providers live` still selects real GitHub collection. Include run reports
to retain the dataset identities actually queried.

Responses report `source_mode`. Optional run reports include `source_snapshots`.
When substrate output is enabled, its `pulse:SourceSnapshot` nodes identify the
observed dataset revision, not merely the sources software build. The registry
version plus local file size, modification time and header digest distinguish
exports; this is a change detector, not a checksum of the entire file. Treat
published snapshots as immutable and give each export an explicit version.

Pipeline cache keys include mode and the current local manifest fingerprint.
Snapshot-mode LLM/hybrid extraction bypasses the pipeline cache because remote
objects are selected during execution and their current identities cannot be
checked in advance. Any extraction that queries a catalog artifact is not stored
in that cache. Missing manifests, identity changes and incomplete local lookups
also prevent successful cache reuse/storage. Individual LLM verdict caches are disabled in snapshot mode
because those historical packets do not retain queried dataset identities.
A pipeline cache hit retains the original graph provenance and reports that no
new extraction was performed.

## Scholarly catalog tools and provenance

The imported `scholar-links.html` inventory covers **31 dataset groups and 120
Rete artifacts**, including historical versions and mirrors. Sources stores its
typed catalog in `config/scholar-snapshots.json`; the supplied HTML remains
unchanged. Discovery is paginated, with compact entries; inspection returns the
full metadata. Availability and search capabilities depend on each artifact.

The same operations are available through authenticated sources HTTP routes
(`/v2/scholar-snapshots/{list,inspect,search,query}`), its MCP server, and
snapshot-mode extractor agents:

- `list_scholar_snapshots`: find dataset groups and exact catalog IDs.
- `inspect_scholar_snapshot`: inspect metadata and the embedded Rete card.
- `search_scholar_snapshot`: bounded term search on an indexed artifact.
- `query_scholar_snapshot`: bounded read-only SPARQL SELECT; federation,
  external dataset clauses and updates are rejected.

These are generic agent tools. They do not create deterministic ontology
mappings for every source; rule-based extraction retains its explicitly mapped
providers. Remote schema inspection is currently unsupported by the pinned
Rete CLI; a bounded predicate query can inspect the vocabulary instead.

Only a successful search/query records a dataset as used. Listing or inspecting
the catalog does not claim that its records contributed to the extraction.
The `extraction_run` graph and optional substrate preserve this chain:

```mermaid
flowchart LR
    Run[Extraction run] -->|prov:used| Rete[Rete snapshot actually queried]
    Rete -->|prov:wasDerivedFrom| Original[Original upstream dataset/export]
    Rete --> Details[URL, observed revision, build timestamp]
    Original --> Metadata[Original URL, version, as-of/export date]
```

The Rete build timestamp and original export date are separate facts. An as-of
date uses `dcterms:date`, not a guessed publication date. Unknown upstream
versions and dates remain absent. Multiple files from one dataset can be used in
one run; they keep separate identities and point to the same original export.

The graph carries only what the ontology names. The file's format and engine,
its HTTP validators (ETag, Last-Modified) and the evidence behind an export's
version and date stay in the run report's `source_snapshots`
(`include_run_report=true`), where reviewed catalog enrichment is kept alongside
the explicit source fields from the remote data card.

The ontology extension is part of the pinned open-pulse-ontology `v3.0.0`
release; until then it was ontology patch 10. Generated models and context
allow `prov:used` on the run and derivation links on snapshots; the canonical
entity shapes are unchanged.

## Performance controls

The sources service coalesces identical local snapshot requests and caches
successful results against observed file identity and query configuration.
Cached envelopes retain both snapshot and original-source provenance. Bounded
per-source and global process limits have separate queue and execution
deadlines; overload or a failed query remains an explicit error.

ROR and Infoscience queries select matching IDs before bounded hydration,
preserving substring matching. Linux-backed storage can reduce Docker Desktop
file-access overhead. Settings and measured 2/4/8-slot comparisons live in the
independent sources checkout's `docs/snapshot-performance.md`; these controls
apply to mapped local snapshots, not generic remote scholar queries.

Hybrid refiners also bound their initial evidence, tool results and cumulative
history. This prevents oversized repository graphs from exhausting the model
window. Selection is explicit and may omit evidence; it is not a reason to
interpret omitted records as absent. See [refiner input budgets](v2-pipeline.md)
for configuration and limits.
