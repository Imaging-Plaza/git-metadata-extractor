# Git Metadata Extractor

Turn a GitHub URL into an [Open Pulse Ontology](https://open-pulse.epfl.ch/ontology) graph with SHACL validation feedback — repositories, the people who built them, the organizations behind them, and the papers they cite.

> 🌐 **In production at**
> - **[imagingplaza.epfl.ch](https://imagingplaza.epfl.ch)** — discovery portal for EPFL imaging software.
> - **[openpulse.science](https://openpulse.science)** — broader EPFL/Swiss open-science software graph.

---

## What it does

The `/v2` API connects a repository, user or organization to software, people,
affiliations and publications. Output follows the **Open Pulse v3 canonical
shapes** of the ontology pinned in `vendor/open-pulse-ontology`, including
platform profiles. API and ontology versions are separate. The pipeline is
deterministic by default (`rule_based`), combining provider lookups with indexed
research sources served by
[open-pulse-sources](https://github.com/sdsc-ordes/open-pulse-sources); LLM
agents are opt-in (`hybrid`, `llm`). SHACL violations are reported as warnings.

Upgrading from 3.x? The output graph, the default runtime and the deployment
changed in 4.0: see the [migration guide](docs/migration-v3-to-v4.md).

**[Open the visual field guide](docs/guide/index.html)**
for C4 architecture diagrams, animated extraction sequences and mapping recipes,
or the interactive [architecture explorer](docs/architecture/explorer/index.html)
to drill from the system context down to code. Run `just docs-serve` and open
`http://127.0.0.1:8000/` to browse both; the guide is the landing page and
reference docs live under `/docs/`. See
[publishing and preview instructions](docs/publishing.md). Use the
[maintenance guide](docs/architecture/maintenance.md) for searchable mapping,
ontology and optional run-report instructions.

Deterministic mappings live in versioned YAML: source adapters prepare facts,
entity mappings build agent payloads, and projections map the reconciled graph
into raw and canonical ontology shapes. Each source/entity has a small mapping;
shared policies cover routing, classification and merging. Start with the
[mapping overview](docs/architecture/overview.md#source-to-ontology-mappings)
or the [mapping editing guide](git_metadata_extractor/mapping/config/README.txt).

---

## Try it in 30 seconds

```bash
# 1. Setup: the submodule holds the pinned ontology shapes
git clone --recurse-submodules https://github.com/Imaging-Plaza/git-metadata-extractor.git
cd git-metadata-extractor
just install-dev
just ontology-prepare  # apply ontology/patches/ to the pinned shapes
cp .env.example .env   # set API_TOKEN and GME_GITHUB_TOKEN; LLM credentials are optional

# 2. Run: mock providers, no external calls; answers with the octocat/Hello-World fixture
just dev-up
just dev-smoke         # one extraction job, summarised and saved under data/dev-instance/
just dev-down

# 3. Run against the real APIs (needs Docker: starts the GIMIE sidecar)
just dev-up --mode live --token-from-env
export API_TOKEN=...   # the value from .env
curl -H "Authorization: Bearer $API_TOKEN" \
  "http://localhost:1234/v2/extract/github.com/Imaging-Plaza/git-metadata-extractor"
just dev-down
```

The dev instance reloads on code changes and keeps mock and live caches apart.
Without `--token-from-env` it generates a throwaway API token that it never
prints, so use `just dev-smoke` instead of `curl`.

The response wraps a JSON-LD graph in `output`, with an extraction-run
descriptor beside it. The default generated context follows the pinned
`v3.0.0-develop` ontology; repository metrics and platform profiles use that
contract. Add `include_run_report=true` to inspect observed stages, retrievals,
validation and known model-usage subtotals without mixing them into entity data.
See the [API reference](docs/v2-api-reference.md) for response fields and the
[pipeline walkthrough](docs/v2-pipeline.md) for execution gates.

---

## More examples

See [runnable Python examples](examples/README.md) for V2 user and organization
extraction, ORCID affiliations, and an offline cache demonstration.

Every `/v2/extract` and `/v2/jobs` call needs the bearer token:

```bash
AUTH="Authorization: Bearer $API_TOKEN"

# Async extraction: returns {"job_id", "status": "pending", "status_url", "submitted_at"}
curl -X POST http://localhost:1234/v2/extract -H "$AUTH" \
     -H "Content-Type: application/json" \
     -d '{"source_url": "https://github.com/epfl-llm/meditron-7b", "include_run_report": true}'

curl -H "$AUTH" http://localhost:1234/v2/jobs/<job_id>   # the result arrives when completed

# Extract a person profile (fans out to their owned repos)
curl -H "$AUTH" "http://localhost:1234/v2/extract/github.com/caviri"

# Extract an organization
curl -H "$AUTH" "http://localhost:1234/v2/extract/github.com/Imaging-Plaza"

# Keep the `_`-prefixed internal fields (bio, avatar, company, ...) in the response
curl -H "$AUTH" "http://localhost:1234/v2/extract/github.com/X?include_internal_fields=true"

# Opt into model-assisted refinement (rule_based is the default; llm is the full LLM run)
curl -H "$AUTH" "http://localhost:1234/v2/extract/github.com/X?agent_runtime=hybrid"
```

`hybrid` and `llm` need a model credential (see [Configuration](#configuration)).
With `V2_SUBSTRATE_ENABLED=true` the response also carries the raw `substrate`
layer, and with a store configured the `/v2/graph/*` endpoints answer what the
accumulated store knows.

Swagger UI: <http://localhost:1234/docs>

---

## Documentation

| Doc | What's in it |
|---|---|
| **[docs/v2-pipeline.md](docs/v2-pipeline.md)** | Agent plans, the post-agent stage order, runtime gates, output layers, caching, env flags. Start here. |
| **[docs/architecture/overview.md](docs/architecture/overview.md)** | One-page orientation: deployment units, layers, source mappings; links the [interactive C4 explorer](docs/architecture/explorer/index.html) |
| [docs/cross-repo-contract.md](docs/cross-repo-contract.md) | The index-layer split: who writes, who reads, version pinning |
| [docs/getting-started.md](docs/getting-started.md) | Install + first run, the long version |
| [docs/v2-api-reference.md](docs/v2-api-reference.md) | `/v2/extract`, `/v2/jobs`, `/v2/graph` endpoints |
| [docs/rag-indices.md](https://github.com/sdsc-ordes/open-pulse-sources/blob/main/docs/rag-indices.md) | Nine RAG indices + federated layer |
| [docs/v2-rag-tools.md](docs/v2-rag-tools.md) | Agent-side RAG tools wired into the pipeline |
| **[docs/migration-v3-to-v4.md](docs/migration-v3-to-v4.md)** | Upgrading to 4.0: output graph, default runtime, sources deployment |
| [docs/migration-v1-to-v2.md](docs/migration-v1-to-v2.md) | `/v1` → `/v2` endpoint mapping |
| [Architecture explorer](docs/architecture/explorer/index.html) | Interactive C4 model: containers, components, flows and data, with RDF export |
| [Ontology explorer](docs/architecture/ontology/index.html) | The pinned Open Pulse Ontology per layer: class diagrams, shapes, merge rules, enumerations |
| [Mapping and ontology maintenance](docs/architecture/maintenance.md) | Update source mappings, schemas and the pinned ontology |
| [Design notes](docs/architecture/design-notes.md) | Current components, data flow and service boundaries |
| [.env.example](.env.example) | Every env var with defaults and notes |

Project site: <https://imaging-plaza.github.io/git-metadata-extractor/>

After the Pages workflow publishes this layout, the visual guide is at the site
root and versioned reference documentation is under `/docs/`.

---

## Repository layout

```
git_metadata_extractor/
  app.py                 # FastAPI app
  api/                   # /v2 routes (extract, jobs, graph, auto-ingest, system)
  pipeline/              # orchestrator (agent plans) + the post-agent stage chains
  agents/llm/            # LLM-backed entity agents, refiners + RAG tools
  agents/rule_based/     # deterministic counterparts (the default runtime)
  providers/             # GitHub, GIMIE, ROR, ORCID, Infoscience clients + the sources HTTP client
  mapping/config/        # versioned YAML mappings and policies (source -> ontology)
  store/                 # Oxigraph writer for the raw substrate
  unify/                 # substrate -> canonical graph, with RDF-star provenance
  schema/                # JSON Schema + JSON-LD context + Pydantic models
  validation/            # strict-schema + SHACL validators, per layer
  experimental/          # pi terminal-agent PoC (not production)

# RAG indices live in https://github.com/sdsc-ordes/open-pulse-sources:
# extraction providers call that service over HTTP; retrieval, ingest/embed
# and all index configuration/storage live in that repo/service.

vendor/open-pulse-ontology/  # pinned ontology submodule (the v3 SHACL shapes)
ontology/patches/            # reviewed local deltas applied on top of the pin
tests/v2/                # default test target
tests/contracts/         # paired-service HTTP contracts + the image smoke
tests/dev/               # stdlib tests for the dev, commit and release helpers
config/                  # experiment profiles, benchmark corpora, service compatibility
docs/                    # MkDocs site source
```

See [configuration ownership](config/README.md) before editing an index config
or choosing an extraction/benchmark profile.

### Sources service compatibility

The extractor uses HTTP; it does not install the sources Python library or
open DuckDB/Qdrant indices. 4.0 pairs with sources **0.2.0**, which serves the
`/v2/retrieval/*` and `/v2/extractor/*` routes; `0.1.2` lacks them. The exact
tested sources commit is recorded in `config/services/sources.lock.json`. Local
development keeps sources as an independent Git checkout in
`dev/open-pulse-sources`, excluded from this repository and its image build
context.

```bash
just sources-setup   # fetch/check the exact sources revision in config/services/sources.lock.json
docker compose -f tools/deploy/docker-compose.yml build gme-api gme-sources
just sources-smoke   # isolated HTTP checks using temporary data
# Start only after configuring API_TOKEN and provider credentials in your environment.
docker compose -f tools/deploy/docker-compose.yml up -d
```

`SOURCES_API_URL` and `SOURCES_API_TOKEN` connect the extractor to sources.
Setup preserves existing branches and rejects dirty or mismatched checkouts
instead of resetting them. Compose wires these and gives sources exclusive
access to the existing index volume; the extractor gets a separate cache/output
volume. No indices are reset or moved when updating the Compose configuration.
See the [cross-repo contract](docs/cross-repo-contract.md) for endpoints and
release order.


## Configuration

Everything is in `.env` — copy `.env.example` and fill in what you need. Required minimum:

- `API_TOKEN` — bearer token guarding `/v2/extract` and `/v2/jobs/{id}`. **Fails closed** (unset → `503` on every protected route). Generate with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
- `GME_GITHUB_TOKEN` — required for any real GitHub call.
- `GIMIE_API_URL` — points at the `gme-gimie-api` sidecar (e.g. `http://gme-gimie-api:15400`); **required for repository extraction** (the `gimie` package was removed from the image).
- `V2_USE_MOCK_PROVIDERS=false` — the code defaults to `true`, which serves the
  `octocat/Hello-World` fixture for every request. Any deployment that should
  reach the real GitHub/ORCID/ROR/Infoscience APIs must set it to `false`.

Default `rule_based` extraction needs no model credential. For explicitly
selected `hybrid` or `llm`, configure `RCP_TOKEN`, `OPENAI_API_KEY`, or
`OPENROUTER_API_KEY` for the selected model.

Optional extractor settings include `INFOSCIENCE_TOKEN`, `SELENIUM_REMOTE_URL`,
`SOURCES_API_URL` and `SOURCES_API_TOKEN`. Indexed-source credentials such as
`HF_TOKEN`, `ZENODO_TOKEN`, `OPENALEX_MAILTO` and `EPFL_GRAPH_USERNAME` /
`EPFL_GRAPH_PASSWORD` belong on the sources service.

All ~40 env vars (with defaults + per-feature explanations) are in [`.env.example`](.env.example).

---

## Testing

```bash
just test-docker       # preferred full check: locked Linux image, no network
just test              # fast loop via testmon (recompiles only what changed)
just test-full         # full deterministic run
just lint              # ruff
just type-check        # mypy
just ci                # lint + type-check + coverage
just prepare-commit    # hooks, ruff against HEAD, the gates the changed paths need
```

`just test*` and `just ci` use the devcontainer's `.venv/bin`; on a Windows
host, run `just test-docker` or call `.venv-win/Scripts/python.exe -m pytest`.

Index-layer test suites live in the
[open-pulse-sources](https://github.com/sdsc-ordes/open-pulse-sources) repo
(`just test` there).

---

## Docker

```bash
# The image ships the v3 SHACL shapes from this submodule; the build fails without it.
git submodule update --init vendor/open-pulse-ontology
docker build -t git-metadata-extractor -f tools/image/Dockerfile .
docker run -it --rm --env-file .env -p 1234:1234 \
    -v ./data:/app/data --name gme --network dev \
    git-metadata-extractor
```

Published images: `ghcr.io/imaging-plaza/git-metadata-extractor:<version>`
(`develop` tracks the develop branch) and
`ghcr.io/sdsc-ordes/open-pulse-sources:<version>`. The production-shaped stack
in `tools/deploy/docker-compose.yml` runs `gme-api`, `gme-sources`,
`gme-gimie-api` and `gme-qdrant`, with optional `gme-selenium` (link veracity)
and `gme-oxigraph` (substrate store). Pin `GME_IMAGE` and `SOURCES_IMAGE`
explicitly in a deployment, and run `just prod-preflight` before bringing it
up. See [docs/getting-started.md](docs/getting-started.md) for the full setup.

---

## Credits

- **Quentin Chappuis** — EPFL Center for Imaging
- **Robin Franken** — SDSC
- **Carlos Vivar Rios** — SDSC / EPFL Center for Imaging

Built at [SDSC](https://datascience.ch) and the [EPFL Center for Imaging](https://imaging.epfl.ch).
