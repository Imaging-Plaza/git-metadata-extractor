---
name: gme-prod-instance
description: Preflight, bring up, fill the EPFL Graph disciplines index of, verify, inspect or tear down the production-shaped Docker Compose stack in tools/deploy/docker-compose.yml (gme-api + GIMIE sidecar + open-pulse-sources + Qdrant, optional Oxigraph substrate store and Selenium), locally or on a Docker host. Use for production-like testing, release checks, substrate/unifier work that needs Oxigraph, deploying the stack, or when every repository comes back with no discipline.
argument-hint: "[preflight|up|fill-epfl-graph|status|smoke|logs|down] [--snapshots] [--substrate] [--context <docker-context>]"
---

# GME production-shaped instance

The stack is defined once, in `tools/deploy/docker-compose.yml`. This skill
drives that file. Don't write a second compose file or start containers by hand.
Read `docs/OPERATIONS_RUNBOOK.md` once if you haven't this session.

Arguments: `$ARGUMENTS` (default: `preflight`, then `up` after the user agrees).

`PY` is the project interpreter (`.venv/bin/python`, or
`.venv-win/Scripts/python.exe` on a Windows host). `COMPOSE` is
`docker compose -f tools/deploy/docker-compose.yml --env-file .env`, plus
`-f tools/deploy/docker-compose.snapshots.yml` for `--snapshots` and
`--context <ctx>` (on `docker`) for a remote host.

## The stack

| Service | Role | Host port | Required |
|---|---|---|---|
| `gme-api` | extraction API (gunicorn, `WORKERS` default 2) | `${APP_PORT:-1234}` | yes |
| `gme-gimie-api` | GIMIE over HTTP for repository metadata | internal | yes (`depends_on`) |
| `gme-sources` | retrieval, snapshots, indices; built from `dev/open-pulse-sources` | `${SOURCES_PORT:-8080}` | yes (`depends_on`) |
| `gme-qdrant` | vectors for sources | internal | yes (for sources) |
| `gme-oxigraph` | substrate quad store | **never published** | only with `V2_SUBSTRATE_ENABLED=true` |
| `gme-selenium` | browser-backed tools, link veracity | internal | optional |

Container names are fixed (`gme-api`, `gme-qdrant`, ...): one stack per Docker
host, and it can't run alongside the devcontainer stack.

## 1. Preflight (always first)

```bash
PY scripts/dev/instance.py preflight          # profile prod
```

It reports names and statuses only: `.env`, `API_TOKEN` and `GME_GITHUB_TOKEN`,
Docker and Compose, the sources checkout against
`config/services/sources.lock.json`, free ports, and the effective non-secret
switches. Act on it:

- **`V2_USE_MOCK_PROVIDERS` not `false`**: the code default is `true`, so this
  "production" stack would serve fixture data. Ask the user to set
  `V2_USE_MOCK_PROVIDERS=false` in `.env`. Don't edit `.env` yourself.
- **sources checkout FAIL**: only a local build needs the checkout. Either
  run `PY scripts/dev/sources_checkout.py` (= `just sources-setup`), which
  never resets existing work, or deploy the published image by setting
  `SOURCES_IMAGE=ghcr.io/sdsc-ordes/open-pulse-sources:<lock version>` in
  `.env`. Preflight then checks the tag against the lock instead. If the
  locked commit isn't published yet, a fresh machine can't fetch it (see
  `docs/cross-repo-contract.md`); stop and tell the user.
- **ports busy**: either the stack is already up (go to *status*) or set
  `APP_PORT` / `SOURCES_PORT` in `.env`.
- Substrate wanted (`--substrate`)? The user sets `V2_SUBSTRATE_ENABLED=true`
  in `.env`. The compose file already points `V2_SUBSTRATE_STORE_URL` at
  `gme-oxigraph`. Cache hits write nothing to the store, so for accumulating a
  corpus also set `V2_PIPELINE_CACHE_ENABLED=false` or use `--refresh` per run.

## 2. Up

Confirm the target first if it isn't the local Docker daemon (see *Remote host*). Then:

```bash
COMPOSE up -d --build                       # everything
COMPOSE up -d --build gme-api               # minimal: pulls in gimie, sources, qdrant
COMPOSE up -d gme-oxigraph                  # add the substrate store later
```

The first build creates `git-metadata-extractor:local` and
`open-pulse-sources:local` (several GB, minutes). To run a published API image
instead: `GME_IMAGE=ghcr.io/<owner>/git-metadata-extractor:<tag> COMPOSE up -d --no-build`.
CI publishes images (`.github/workflows/publish_image_in_GHCR.yaml`). This skill never pushes.

Snapshot mode (`--snapshots`) needs `SNAPSHOT_DATA_DIR` (existing Rete files)
and `SNAPSHOT_REGISTRY_FILE` set to host paths. Both are mounted read-only.
Snapshot mode never falls back to live scholarly APIs; see `docs/snapshot-sources.md`.

## 3. Fill the EPFL Graph index (new volume, or a new epfl-graph release)

`rule_based_disciplines` picks a repository's disciplines from the EPFL Graph
index in sources. When that index is empty, every repository gets no
discipline. The pipeline doesn't fail; it only adds the warning "the EPFL Graph
search returned no categories". A new `gme-data` volume starts empty, so check
the index after the first `up`:

```bash
COMPOSE exec gme-sources python -m open_pulse_sources.index.epfl_graph status
```

`"categories": 0` means the index is empty. Fill it from the published
`epfl-graph` `.rete`. This needs no EPFL network and no graphai credentials,
and takes about 5 minutes:

```bash
COMPOSE exec gme-sources python -m open_pulse_sources.index.epfl_graph ingest-rete       # 2,226 categories, ~1 min
COMPOSE exec gme-sources python -m open_pulse_sources.index.epfl_graph enrich-wikidata   # Wikidata QIDs
COMPOSE exec gme-sources python -m open_pulse_sources.index.epfl_graph enrich-wikipedia  # Wikipedia extracts
COMPOSE exec gme-sources python -m open_pulse_sources.index.epfl_graph embed             # vectors into Qdrant
COMPOSE exec gme-sources python -m open_pulse_sources.index.epfl_graph search "computational biology" --top-k 3
```

- **Requirements.** `ingest-rete` needs sources 0.4.0 or later. Inside the
  EPFL network, `ingest` (graphai, `EPFL_GRAPH_USERNAME` and
  `EPFL_GRAPH_PASSWORD`) can replace the first step. `embed` and `search` need
  `RCP_TOKEN` in `.env`, which `gme-sources` reads. Report whether it is set,
  never its value. The container needs outbound HTTPS to data.graphplaza.com,
  wikidata.org and wikipedia.org.
- **Expected result.** 2,226 categories, about 2,225 with a QID, and 2,179
  embedded points (only depth 3 and deeper is embedded). The final `search`
  returning categories shows that Qdrant and the embedding credential work.
- **Re-running is safe.** Every step upserts or fills only what is missing.
  Run all four again when a new `epfl-graph` `.rete` is published.
- **Fill before serving extractions.** DuckDB allows one writer, so a
  discipline lookup made during the fill may fail with a warning.
- **Cached results stay stale.** Extractions made while the index was empty
  stay in the pipeline cache with no discipline. Re-extract them with
  `refresh` (`smoke --refresh`, or `"refresh": true` in the request body).
  `POST /v2/cache/clear` would also clear them, but it wipes every provider
  cache too.
- **Remote host.** The fill writes to that host's volumes: state the host and
  get a yes first, as for `up`.

## 4. Verify (don't report "up" without this)

```bash
COMPOSE ps                                                   # all running, none restarting
curl -s http://localhost:${APP_PORT:-1234}/v2/health         # open; expect healthy
curl -s http://localhost:${SOURCES_PORT:-8080}/health        # open; sources liveness
PY scripts/dev/instance.py smoke https://github.com/sdsc-ordes/gimie \
   --api-url http://localhost:${APP_PORT:-1234} --token-from-env
```

The smoke step submits a real job with the `.env` token and saves the response
under `data/dev-instance/`. A healthy process doesn't prove upstream APIs,
model capacity or particular indices work, so read the smoke summary's warnings
and validation rows too. "the EPFL Graph search returned no categories" among
them means the index is empty: go back to step 3. With the substrate on, an authenticated
`GET /v2/graph/status` shows what the store accumulated.

The image ships the v3 ontology shapes (the pinned submodule plus
`ontology/patches/`), so `shacl_gate` validates against the canonical shapes
as a dev instance does. Building it needs the submodule checked out
(`git submodule update --init vendor/open-pulse-ontology`); without it the
build fails. An image built before 2026-12-02 lacks them and reports spurious
"Node ... is closed" violations on `pulse:hasProfile`, `pulse:ror` and
`pulse:hasOrganizationProfile`: rebuild it rather than reading those as data
problems.

## 5. Inspect and stop

```bash
COMPOSE logs --tail 200 gme-api            # or gme-sources, gme-gimie-api
COMPOSE down                               # stop; named volumes are kept
```

Never `down -v`, `docker volume rm` or `docker system prune` unless the user
explicitly asks. The volumes hold the sources indices (`gme-data`), Qdrant
vectors and the append-only substrate (`gme-oxigraph-storage`), and losing
them is not recoverable by re-running. No global container stop commands on
shared hosts.

## Remote host

`docker --context <ctx>` or `DOCKER_HOST=ssh://user@host` runs the same
commands against another daemon. Build contexts are read locally and sent to
it. Deploying there is outward-facing: state the host, the services and the
image tags, and get an explicit yes before `up` or `down`. On any host
reachable by others:

- Put `gme-api` behind a TLS reverse proxy. `API_TOKEN` must be strong: the
  user generates it themselves (`python -c "import secrets; print(secrets.token_urlsafe(32))"`)
  and pastes it into `.env`, so it never passes through the conversation.
- Never publish Oxigraph's port. It has no authentication and its `/store`
  endpoint is writable. It stays on the compose network.
- `SOURCES_PORT` is published by default; firewall it unless clients need it.

## Rules

- Report names and statuses, never values, for anything from `.env`.
- Don't modify `.env`, the compose files or the lock file as part of bringing a stack up.
- Report the exact commands run and their outcomes, including failed health or smoke checks.
