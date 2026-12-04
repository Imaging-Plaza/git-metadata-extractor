---
name: gme-dev-instance
description: Start, check, smoke-test or stop a local development instance of the git-metadata-extractor API (uvicorn with auto-reload). Mock providers by default; live GitHub/ORCID/ROR/Infoscience with a GIMIE sidecar on request. Use when someone wants to run the service locally, try a code change against the real app, get a sample /v2/extract response, or shut a dev server down.
argument-hint: "[up|status|smoke|down] [mock|live] [source-url]"
---

# GME development instance

Everything goes through `scripts/dev/instance.py` (stdlib only). It starts uvicorn
detached, waits for `/v2/health`, records state in the git-ignored
`.cache/dev-instance/`, and never prints a token. Don't hand-roll `uvicorn`
commands or reuse `just serve-dev` for this: the helper is what keeps mock and
live caches apart and the API token out of the transcript.

Arguments: `$ARGUMENTS` (default: `up mock`).

## 1. Pick the interpreter

The script launches the server with the interpreter that runs it, so use the
project virtualenv:

| Host | Interpreter |
|---|---|
| Linux, macOS, devcontainer | `.venv/bin/python` |
| Windows host | `.venv-win/Scripts/python.exe`. There, `.venv` is the devcontainer's Linux venv |
| Neither exists | create one: `uv venv && uv pip install -e ".[dev]"` |

Below, `PY` stands for that path. `just` recipes assume bash and `.venv/bin`; on
a Windows host call the script directly.

## 2. Run the requested action

| Action | Command | Notes |
|---|---|---|
| start (mock) | `PY scripts/dev/instance.py up` | fixture providers, no Docker, no API quota |
| start (live) | `PY scripts/dev/instance.py up --mode live` | needs `GME_GITHUB_TOKEN`; starts container `gme-dev-gimie-api` on 127.0.0.1:7000 (builds `tools/gimie-api` on first use) |
| status | `PY scripts/dev/instance.py status` | process + `/v2/health` |
| smoke | `PY scripts/dev/instance.py smoke [URL] [--runtime hybrid] [--refresh]` | async job, saves the full response to `data/dev-instance/<owner>--<repo>.json` |
| stop | `PY scripts/dev/instance.py down` | stops uvicorn and the sidecar this helper started |

Useful flags for `up`: `--port N` (default 1234), `--no-reload`,
`--gimie-url URL` (reuse a running sidecar), `--token-from-env` (use the
`API_TOKEN` from `.env` instead of a generated one, e.g. to call it with your
own tools).

After `up`, report the URL, `/docs`, the health status and the mode. Offer a
smoke run if the user wants to see it working, and then offer
`/gme-explain-data` on the saved JSON.

## 3. What to know when reporting results

- **Mock mode serves one fixture repository** (`octocat/Hello-World` from
  `tests/v2/fixtures/providers/github/`) whatever URL is asked. It's good for
  checking that code paths and stages run. It says nothing about real data quality.
- **Live mode calls real APIs** and spends the user's GitHub quota (health
  shows the remaining budget). Rule-based extraction of a mid-size repository
  takes 1-3 minutes. `hybrid`/`llm` runtimes additionally need a model
  credential (`RCP_TOKEN`, `OPENAI_API_KEY` or `OPENROUTER_API_KEY`).
- **Environment precedence**: `.env` < process environment < the mode's
  overrides (`V2_USE_MOCK_PROVIDERS`, `API_TOKEN`, `GIMIE_API_URL`,
  `V2_PROVIDER_CACHE_PATH`). Each mode caches under
  `.cache/dev-instance/<mode>/`, so mock results never answer live requests.
- **A repeated smoke is a pipeline-cache hit** (`run_status: cache_hit`, same
  run id). Pass `--refresh` for a fresh run.
- `github_token: degraded` in health means `GME_GITHUB_TOKEN` is missing or the
  probe failed. It doesn't matter in mock mode.
- Want the substrate (raw named graphs) in the response? Start with
  `V2_SUBSTRATE_ENABLED=true` set in the shell environment for that command.
- Need sources, Qdrant, Oxigraph or Selenium as well? That's the
  production-shaped Compose stack (`/gme-prod-instance`) or the VS Code
  devcontainer in `.devcontainer/`. The Compose container names are fixed, so
  the devcontainer stack and the deploy stack can't run side by side.

## 4. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `cannot import uvicorn` | wrong interpreter, see step 1 |
| `port 1234 is busy` | another server; `--port 18234`, or `status` to see if it's ours |
| `server process exited during startup` | the log tail is printed; full log in `.cache/dev-instance/server.log` |
| repository extraction fails mentioning gimie | live mode without a sidecar; don't pass an unreachable `--gimie-url` |
| `401` from smoke | token mismatch: `--api-url` targets another instance and uses `API_TOKEN` from `.env` |
| `an instance is already running` | `status`, then `down` before `up` again |
| every repository has no discipline; warning "the EPFL Graph search returned no categories" | the EPFL Graph index of the sources service named by `SOURCES_API_URL` is empty. Fill it there with the four commands in `/gme-prod-instance` step 3, run in that stack's `gme-sources` container (`docker ps --format '{{.Names}}' \| grep sources` names it; `docker exec <name> python -m open_pulse_sources.index.epfl_graph <step>`), then re-run the smoke with `--refresh` |

## Rules

- Never print, `cat` or paste `.cache/dev-instance/state.json` or `.env`: they hold tokens.
- Never edit `.env`. Put per-run overrides in the command's environment.
- Stop only what this helper started (`down`). No global kill or `docker stop` commands.
