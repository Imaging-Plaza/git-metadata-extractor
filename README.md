# Git Metadata Extractor

Turn a GitHub repository, user or organization URL into an
[Open Pulse Ontology](https://open-pulse.epfl.ch/ontology) graph: the software,
the people who built it, their organizations and the papers they cite, as
SHACL-validated JSON-LD.

> In production at [imagingplaza.epfl.ch](https://imagingplaza.epfl.ch) and
> [openpulse.science](https://openpulse.science).

A FastAPI service (`/v2`) that runs a deterministic pipeline by default
(`rule_based`), with optional LLM refinement (`hybrid`, `llm`). Indexed research
sources are served over HTTP by
[open-pulse-sources](https://github.com/sdsc-ordes/open-pulse-sources).
Upgrading from 3.x: see the [migration guide](docs/migration-v3-to-v4.md).

**Documentation:** <https://imaging-plaza.github.io/git-metadata-extractor/>,
including the interactive [architecture explorer](docs/architecture/explorer/index.html)
and [ontology](docs/architecture/ontology/index.html).

---

## Minimal configuration

Keys go in `.env`. Start from `cp .env.example .env`, which already holds
placeholders for the first two.

| Key | Mock dev | Live dev | Production |
|---|---|---|---|
| `API_TOKEN`: the bearer token clients send | generated | generated, or yours with `--token-from-env` | **required** |
| `GME_GITHUB_TOKEN`: a GitHub personal access token | not used | **required** | **required** |
| `V2_USE_MOCK_PROVIDERS=false` | not used | set by `dev-up` | **required** |
| `GME_IMAGE`, `SOURCES_IMAGE`: the image tags to run | not used | not used | **required** |
| `RCP_TOKEN`, `OPENAI_API_KEY` or `OPENROUTER_API_KEY` | only for `hybrid` / `llm` | only for `hybrid` / `llm` | only for `hybrid` / `llm` |

- **`API_TOKEN`.** Generate it with
  `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`. Unset, the
  protected routes answer 503.
- **`GME_GITHUB_TOKEN`.** Read-only access to public repositories is enough.
  It may be a comma-separated pool of tokens. In that case, also set
  `GIMIE_ACCESS_TOKEN` to one of them, because the GIMIE sidecar takes only one.
- **Optional.** Everything else is optional. Compose reuses `API_TOKEN` as the
  token between the API and sources unless you set `SOURCES_API_TOKEN`.
  `INFOSCIENCE_TOKEN` is only for protected Infoscience routes. Index credentials
  (`HF_TOKEN`, `ZENODO_TOKEN`, ...) belong to the sources service.
  [`.env.example`](.env.example) documents every variable.

---

## Start developing

You need Git, Docker, and either VS Code with the Dev Containers extension or
Python 3.10–3.13 with [uv](https://docs.astral.sh/uv/) and
[just](https://just.systems).

```bash
git clone --recurse-submodules https://github.com/Imaging-Plaza/git-metadata-extractor.git
cd git-metadata-extractor
cp .env.example .env      # see Minimal configuration: mock mode needs no keys
```

**Devcontainer (recommended).** It runs the API next to the sources service,
Qdrant, Selenium and the GIMIE sidecar. The sources service is built from a
separate checkout, so fetch it first:

```bash
python3 scripts/dev/sources_checkout.py   # dev/open-pulse-sources at the locked revision
```

Then *Reopen in Container*. The container creates `.venv` and installs the dev
extras. In its terminal:

```bash
just ontology-prepare    # apply ontology/patches/ to the pinned shapes
just dev-up              # API on :1234 with mock providers; reloads on code changes
just dev-smoke           # one extraction job, summarised under data/dev-instance/
just dev-down
just dev-up --mode live --gimie-url http://gme-gimie-api:15400 --token-from-env
```

**Without the devcontainer.** Use a local virtualenv. Live mode starts the
GIMIE sidecar in Docker itself:

```bash
uv venv && source .venv/bin/activate
just install-dev
just ontology-prepare
just dev-up                                # mock providers: no external calls
just dev-smoke
just dev-down
just dev-up --mode live --token-from-env   # real GitHub, ORCID, ROR, Infoscience
```

Without `SOURCES_API_URL`, the indexed lookups are skipped with a warning; the
devcontainer sets it. Mock mode always answers with the `octocat/Hello-World`
fixture. On Windows, prefer the devcontainer: the `just` recipes assume bash
and `.venv/bin`.

Before committing:

```bash
just test-docker         # the full suite in the locked Linux image
just prepare-commit      # hooks, ruff, the gates your changed paths need, a secret scan
```

---

## Run in production

The stack is `tools/deploy/docker-compose.yml`:

| Service | Role |
|---|---|
| `gme-api` | the extraction API, on port 1234 |
| `gme-sources` | open-pulse-sources, on port 8080 |
| `gme-qdrant` | the vector store for sources |
| `gme-gimie-api` | the GIMIE sidecar, built from `tools/gimie-api` |
| `gme-oxigraph` | optional: the substrate store |
| `gme-selenium` | optional: a browser for link checks |

Run it from a checkout of the release tag with the published images:

```bash
git clone --branch v4.3.0 https://github.com/Imaging-Plaza/git-metadata-extractor.git
cd git-metadata-extractor
cp .env.example .env      # set API_TOKEN and GME_GITHUB_TOKEN (see Minimal configuration)
cat >> .env <<'EOF'
V2_USE_MOCK_PROVIDERS=false
GME_IMAGE=ghcr.io/imaging-plaza/git-metadata-extractor:4.3.0
SOURCES_IMAGE=ghcr.io/sdsc-ordes/open-pulse-sources:0.4.0
EOF

python3 scripts/dev/instance.py preflight     # .env, Docker, images, ports; prints no secrets
docker compose -f tools/deploy/docker-compose.yml --env-file .env up -d
curl -s http://localhost:1234/v2/health
python3 scripts/dev/instance.py smoke https://github.com/sdsc-ordes/gimie \
    --api-url http://localhost:1234 --token-from-env
```

- **`V2_USE_MOCK_PROVIDERS=false` is required.** The code defaults to mock
  providers, which serve fixture data.
- **TLS.** Put port 1234 behind your TLS reverse proxy, so the bearer token
  never travels in clear.
- **Indices.** A new stack starts with empty indices: populate them through
  open-pulse-sources (see its documentation).
- **LLM runtimes.** `hybrid` and `llm` need `RCP_TOKEN`, `OPENAI_API_KEY` or
  `OPENROUTER_API_KEY`.
- **Upgrade.** Change the image tags in `.env` and run `up -d` again.
- **Stop.** `docker compose ... down` keeps the named volumes: the indices, the
  caches and the substrate. Never run `down -v` on a deployment you want to
  keep.

The [operations runbook](docs/OPERATIONS_RUNBOOK.md) covers the optional
services and troubleshooting.

---

## Use the API

The `/v2` routes need the bearer token, except `/v2/health`. The Swagger UI at
`/docs` is open.

```bash
AUTH="Authorization: Bearer $API_TOKEN"

# Synchronous: a repository, a user (github.com/<login>) or an organization
curl -H "$AUTH" "http://localhost:1234/v2/extract/github.com/sdsc-ordes/gimie"

# Asynchronous: submit, then poll the status_url
curl -X POST http://localhost:1234/v2/extract -H "$AUTH" -H "Content-Type: application/json" \
     -d '{"source_url": "https://github.com/sdsc-ordes/gimie", "agent_runtime": "hybrid"}'
curl -H "$AUTH" http://localhost:1234/v2/jobs/<job_id>
```

The graph comes back in `output`, with a run descriptor beside it in
`extraction_run`. Add `include_run_report=true` to see which stages ran, what
was retrieved and how validation went. See the
[API reference](docs/v2-api-reference.md) and [examples](examples/README.md).

---

## Credits

- **Quentin Chappuis**, EPFL Center for Imaging
- **Robin Franken**, SDSC
- **Carlos Vivar Rios**, SDSC / EPFL Center for Imaging

Built at [SDSC](https://datascience.ch) and the
[EPFL Center for Imaging](https://imaging.epfl.ch).
