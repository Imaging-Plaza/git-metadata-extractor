# Getting Started

## 1. Install dependencies

This project uses [`uv`](https://docs.astral.sh/uv/) for dependency management.

```bash
just install-dev          # uv pip install -e ".[dev]"
```

This installs only the extractor. Indexed retrieval runs in the separate
sources service, whose local checkout belongs at `dev/open-pulse-sources`.
Run `just sources-setup` to fetch/verify the commit recorded in
`config/services/sources.lock.json`, then build it with `just sources-build`.
The pinned sources commit is published. Existing checkouts are preserved and
validated. You can
also run the matching development branch on
another host. See the [service contract](cross-repo-contract.md) for the
required branch, Docker setup and connection settings.

### Nix development shell

Run `nix develop` for Python 3.12, uv, just, Git/GitHub tools and Docker clients.
Supported systems are x86-64/ARM64 Linux and Apple Silicon macOS; the pinned
nixpkgs no longer supports Intel macOS.
The shell activates an existing Python 3.12 `.venv` when usable; it never
deletes or recreates an environment. For a fresh checkout, follow the printed
`uv venv --python ... .venv` command, then `source .venv/bin/activate` and
`just install-dev`. Python packages remain managed by uv.

Docker needs a separately running daemon. Sources, GIMIE and optional Oxigraph
run as separate services; entering the shell does not start them. When running
the extractor on the host, configure host-reachable service URLs in `.env`;
Compose service names resolve inside their Docker network. Snapshot/index
configuration belongs to sources. See the [service contract](cross-repo-contract.md).

## 2. Configure environment

Create `.env` from the template and edit:

```bash
cp .env.example .env
```

Required to serve `/v2/extract`:

- `GME_GITHUB_TOKEN` — `/v2/health` flips to `degraded` without it.
- `API_TOKEN` — bearer token guarding `/v2/extract` and `/v2/jobs/{id}`. **Fails closed**: missing →
  every protected request returns `503` (no dev bypass). Generate with
  `python -c "import secrets; print(secrets.token_urlsafe(32))"`. See
  [Authentication](v2-api-reference.md#authentication).

Optional integrations:

- For explicitly selected `hybrid` or `llm` enrichment, configure a model
  credential (`RCP_TOKEN`, `OPENAI_API_KEY`, or `OPENROUTER_API_KEY`) matching
  the active profile in `git_metadata_extractor/agents/llm/model_config.py`.
  Default `rule_based` extraction requires no model credential.

- `INFOSCIENCE_TOKEN` — protected Infoscience routes only.
- `SELENIUM_REMOTE_URL` — enables the link-veracity pipeline stage and
  the `fetch_link_content_via_selenium` LLM tool.

Public Infoscience searches do not send the configured token. For an explicit
authenticated request, a valid token can still receive `403: No user agreement
accepted`; the account owner must accept the service agreement through Infoscience
before that account can use authenticated search.

Per-indexer politeness (only needed when running the corresponding
indexer):

- `HF_TOKEN` — HuggingFace Hub. Anonymous IPs share a 500-req / 5-min
  bucket; authenticated raises that to 1k API + 5k resolver requests.
  Required in practice for the Switzerland sweep.
- `ZENODO_TOKEN` — raises page size from 25 to 100.
- `OPENALEX_MAILTO` — moves you to the OpenAlex polite pool.
- `EPFL_GRAPH_USERNAME` / `EPFL_GRAPH_PASSWORD` — EPFL Graph API.

V2 pipeline knobs (most-touched; full list in [README.md](https://github.com/Imaging-Plaza/git-metadata-extractor/blob/main/README.md)
and `.env.example`):

- `V2_AGENT_RUNTIME_DEFAULT` (default `rule_based`) — runtime selector when the
  query omits `agent_runtime`.
- `V2_USE_MOCK_PROVIDERS` (default `true`) — set `false` to hit real APIs.
- `V2_LINK_VERACITY_ENABLED` (default `true`) — turn off in batch runs.
- `V2_APPLY_CRITIC_PRUNING` (default `false`) — enable critic drop suggestions.
- `V2_PROVIDER_CACHE_PATH` (default `.cache/v2/providers.db`) — use a
  separate path per run profile (LLM vs. rule-based) for isolation.
- `V2_<INDEX>_RAG_ENABLED` (default `true`) — toggle RAG tools per index
  (`INFOSCIENCE`, `ETHZ_RESEARCH_COLLECTION`, `HUGGINGFACE`, `OPENALEX`,
  `ZENODO`, `ORCID`, `ROR`).
- `SOURCES_API_URL` and `SOURCES_API_TOKEN` — authenticated retrieval service.
  The devcontainer wires `http://gme-sources:8080`; Qdrant and index settings
  belong to that service, not the extractor.
- `GIMIE_API_URL` — **required for repository extraction.** GIMIE runs as the
  `gme-gimie-api` sidecar (the `gimie` package was removed from the image); the
  devcontainer compose sets this to `http://gme-gimie-api:15400` for you. Outside
  the devcontainer, either point it at a running sidecar or `pip install
  gimie==0.7.2` for in-process extraction. See
  [GIMIE operations guide](OPERATIONS_RUNBOOK.md#gimie-sidecar).

## 3. Run the API locally

```bash
just serve-dev            # uvicorn + auto-reload on package *.py changes
```

Default port is `1234`. Override with `HOST=0.0.0.0 PORT=8080 just serve-dev`.

- Swagger UI: <http://localhost:1234/docs>
- v2 health: <http://localhost:1234/v2/health>
- Stop the server: `just serve-stop`

Smoke-test extraction (export `API_TOKEN` first so the snippets work as-is):

```bash
export API_TOKEN=...   # value from .env

# sync, JSON-LD
curl -s -H "Authorization: Bearer $API_TOKEN" \
  "http://localhost:1234/v2/extract/github.com/octocat/Hello-World?output_format=jsonld" | jq

# sync, JSON, rule-based runtime
curl -s -H "Authorization: Bearer $API_TOKEN" \
  "http://localhost:1234/v2/extract/github.com/octocat/Hello-World?output_format=json&agent_runtime=rule_based" | jq

# async (returns 202 + job_id; poll /v2/jobs/{id})
curl -s -X POST "http://localhost:1234/v2/extract" \
  -H "Authorization: Bearer $API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"source_url": "github.com/octocat/Hello-World", "output_format": "json"}' | jq

# health check (no auth needed)
curl -s "http://localhost:1234/v2/health" | jq
```

## 4. Run tests and checks

The `justfile` recipes invoke `.venv/bin/python -m pytest` directly; you
do not need to set `PYTHONPATH` or rely on a global `pytest`.

```bash
just test                # fast loop via testmon
just test-full           # full deterministic run (parallelized)
just test-coverage       # with coverage
just lint                # ruff
just type-check          # mypy
just check               # lint + type-check
just ci                  # lint + type-check + coverage
```

Opt-in real-provider tests (require credentials and live network):

```bash
just test-llm-integration
just test-live
```

If testmon selection looks stale: `rm -f .testmondata` then `just test-full`.

## 5. Try the RAG indices

The index layer (ingest / embed / search CLIs, federated search, and the
`/v2/indices/*` management API) lives in the
[open-pulse-sources](https://github.com/sdsc-ordes/open-pulse-sources)
repo — clone it and run its recipes there; common shape:

```bash
# in an open-pulse-sources checkout
just openalex-ingest --scope epfl      # idempotent — skips already-ingested
just openalex-embed                    # only embeds new chunks
just openalex-search "swiss german LLM" --top-k 5

# Federated (cross-index)
just gme-indices                                 # list registered adapters
just gme-search "Swiss German LLM" --top-k 10
just gme-entity 0000-0001-9534-3870              # by ORCID, ROR, DOI, HF slug, …
```

The extractor requests records over the sources HTTP API. Only sources opens
the resulting Qdrant and DuckDB stores under its `INDEX_DATA_DIR`.

See [RAG Indices Overview](https://github.com/sdsc-ordes/open-pulse-sources/blob/main/docs/rag-indices.md) for the full per-index
inventory, scopes, and storage layout.

## 6. Build and preview docs

```bash
uv pip install -e ".[docs]"
just docs-serve          # the site at /, which opens the reference docs at /docs/
just docs-build          # strict build of the complete site
```

Publish (CI handles `main` and tag pushes; manual commands available):

```bash
just docs-deploy-dev                  # dispatch the main publishing workflow
just docs-deploy-release 3.1.0         # rebuild v3.1.0 in the archive
```

See [Documentation publishing](publishing.md) for GitHub Pages configuration,
version routes and preview behavior. Local preview is at
`http://127.0.0.1:8000/`; rerun `docs-serve` after edits.

## Local workflow

```mermaid
flowchart LR
    A[Edit code or prompts] --> B[Run tests + lint]
    B --> C[just serve-dev]
    C --> D[Call /v2/extract / inspect output]
    D --> A
```

## CLI status

- The primary production interface is the FastAPI service (`git_metadata_extractor/app.py`).
- For batch extractions: `scripts/v2/batch_extract.sh` reads a hardcoded
  URL list and drives `/v2/extract` with configurable parallelism
  (resumable — skips already-completed result files).
- The RAG index CLIs live in the
  [open-pulse-sources](https://github.com/sdsc-ordes/open-pulse-sources) repo.
