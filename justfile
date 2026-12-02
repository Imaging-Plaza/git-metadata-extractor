# Git Metadata Extractor - Task Runner
# Usage: just <command>

# Auto-load .env so API_TOKEN (and other vars) are visible to recipes.
set dotenv-load := true

# Default host and port (can be overridden with HOST=value PORT=value just serve)
HOST := env_var_or_default("HOST", "0.0.0.0")
PORT := env_var_or_default("PORT", "1234")
WORKERS := env_var_or_default("WORKERS", "4")

# Default recipe - show available commands
default:
    @just --list

# List local experiment components (collectors and agent implementations).
pipeline-list:
    python -m git_metadata_extractor.experiments list

# Validate a YAML pipeline profile without making model/provider calls.
pipeline-validate profile:
    python -m git_metadata_extractor.experiments validate {{quote(profile)}}

# Run a local benchmark matrix; pass --profile, --corpus and a new --output path.
pipeline-benchmark *args:
    python -m git_metadata_extractor.experiments benchmark {{args}}

# ============================================================================
# Installation & Setup
# ============================================================================

# Install dependencies from pyproject.toml
install:
    uv pip install .

# Install extractor dependencies. Sources runs in its own environment/container.
install-dev:
    uv pip install -e ".[dev]"

# Fetch the tested sources commit; preserve existing checkouts and local work.
sources-setup:
    python scripts/dev/sources_checkout.py

# Validate the local pairing without fetching or changing either checkout.
sources-check:
    python scripts/dev/sources_checkout.py --check

# Build the independent sources image after checking its compatibility lock.
sources-build: sources-check
    docker compose -f tools/deploy/docker-compose.yml build gme-sources

# Exercise both built images over HTTP with temporary stores and no upstream access.
sources-smoke:
    python scripts/dev/smoke_sources.py

# Set up development environment (install + create .env if needed)
setup:
    @echo "Setting up Git Metadata Extractor development environment..."
    pip install -e .
    @if [ ! -f .env ]; then cp .env.example .env; echo ".env created from .env.example — fill in API_TOKEN and GME_GITHUB_TOKEN; an LLM credential is optional for hybrid/llm."; else echo ".env file already exists."; fi
    @echo "Setup complete!"

# ============================================================================
# Running the API Server
# ============================================================================

# Serve the FastAPI app in production mode
serve:
    uvicorn git_metadata_extractor.app:app --host {{HOST}} --port {{PORT}} --workers {{WORKERS}}

# Serve the FastAPI app in development mode with auto-reload
# Watches only the package for `.py` changes — keeps in-flight requests alive
# when extraction outputs, logs, or test files change.
serve-dev:
    uvicorn git_metadata_extractor.app:app --host {{HOST}} --port {{PORT}} --reload --reload-dir git_metadata_extractor --reload-include '*.py'

# Serve in development mode with debug logging
serve-dev-debug:
    LOG_LEVEL=DEBUG uvicorn git_metadata_extractor.app:app --host {{HOST}} --port {{PORT}} --reload --reload-dir git_metadata_extractor --reload-include '*.py' --log-level debug

# Serve with single worker (useful for debugging)
serve-single:
    uvicorn git_metadata_extractor.app:app --host {{HOST}} --port {{PORT}} --workers 1

# Serve using gunicorn (production-ready)
serve-gunicorn:
    gunicorn git_metadata_extractor.app:app --workers {{WORKERS}} --worker-class uvicorn.workers.UvicornWorker --bind {{HOST}}:{{PORT}}

# Stop any uvicorn/gunicorn process listening on PORT.
# SIGTERM first; falls back to SIGKILL if anything is still bound after 2s.
serve-stop:
    #!/usr/bin/env bash
    set -u
    pids=$(lsof -ti :{{PORT}} 2>/dev/null || true)
    if [ -z "$pids" ]; then
        echo "no server listening on :{{PORT}}"
        exit 0
    fi
    echo "stopping pids on :{{PORT}}: $pids"
    kill $pids 2>/dev/null || true
    sleep 2
    pids=$(lsof -ti :{{PORT}} 2>/dev/null || true)
    if [ -n "$pids" ]; then
        echo "force-killing: $pids"
        kill -9 $pids 2>/dev/null || true
    fi
    if lsof -i :{{PORT}} >/dev/null 2>&1; then
        echo "port :{{PORT}} still in use"; exit 1
    fi
    echo "port :{{PORT}} free"

# Start a background dev instance (mock providers; `just dev-up --mode live` for real APIs)
dev-up *args:
    python scripts/dev/instance.py up {{args}}

# Show the dev instance and its health
dev-status:
    python scripts/dev/instance.py status

# Run one extraction job against the dev instance and save the response
dev-smoke *args:
    python scripts/dev/instance.py smoke {{args}}

# Stop the dev instance and the GIMIE sidecar it started
dev-down:
    python scripts/dev/instance.py down

# Check prerequisites for the Compose stack (names and statuses only)
prod-preflight:
    python scripts/dev/instance.py preflight --profile prod

# Prepare a commit: hooks, ruff and the gates the changed paths need, plus a secret scan.
# `just prepare-commit PATH... [--full]`; nothing is staged or committed.
prepare-commit *args:
    python scripts/dev/prepare_commit.py run {{args}}

# Release status, or readiness for VERSION (tags, CHANGELOG, CI notes, sources pairing)
release-check *args:
    python scripts/dev/prepare_release.py check {{args}}

# Set VERSION in pyproject.toml/uv.lock and date its CHANGELOG section; no commit or tag
release-bump version *args:
    python scripts/dev/prepare_release.py bump {{version}} {{args}}

# Print the GitHub Release body CI will extract from CHANGELOG.md
release-notes *args:
    python scripts/dev/prepare_release.py notes {{args}}

# ============================================================================
# Explainer pages (self-contained HTML under data/explain/)
# ============================================================================

# Explain the prepared Open Pulse Ontology as an HTML page
explain-ontology *args:
    python scripts/explain/ontology_page.py {{args}}

# Regenerate the ontology page the docs publish (docs/architecture/ontology/).
# Run after changing the ontology pin, ontology/patches/ or merge.yaml;
# tests/v2/test_explain_pages.py fails while it is stale.
docs-ontology:
    python scripts/explain/ontology_page.py --docs

# Explain one /v2/extract response as an HTML page
explain-data file *args:
    python scripts/explain/data_page.py {{quote(file)}} --ontology-href ontology.html {{args}}

# Architecture explorer (docs/architecture/explorer/): status | relink [--write] | build [--accept] | verify
architecture *args:
    python scripts/docs/architecture_explorer.py {{args}}

# ============================================================================
# CLI Commands
# ============================================================================

# ============================================================================
# Docker Commands
# ============================================================================

# Build the Docker image (it ships the v3 shapes from the ontology submodule)
docker-build:
    git submodule update --init vendor/open-pulse-ontology
    docker build -t git-metadata-extractor -f tools/image/Dockerfile .

# Run the Docker container in production mode
docker-run:
    docker run -it --rm --env-file .env -p {{PORT}}:{{PORT}} --name git-metadata-extractor git-metadata-extractor

# Run the Docker container in development mode with volume mount
docker-dev:
    docker run -it --env-file .env -p {{PORT}}:{{PORT}} -v .:/app --entrypoint bash git-metadata-extractor

# Run the Docker container with bash entrypoint
docker-shell:
    docker run -it --env-file .env -p {{PORT}}:{{PORT}} -v .:/app --entrypoint bash git-metadata-extractor

# Start Selenium container for ORCID functionality
docker-selenium:
    docker run --rm -d -p 4444:4444 -p 7900:7900 --shm-size="2g" --name selenium-standalone-firefox selenium/standalone-firefox

# Stop Selenium container
docker-selenium-stop:
    docker stop selenium-standalone-firefox

# Build and run Docker container
docker-up: docker-build docker-run

# ============================================================================
# Testing
# ============================================================================

# Run fast local tests (impacted tests via testmon, no coverage, parallelized) TOKEN are provided empty to avoid trigering a real API call.
test:
    OPENAI_API_KEY= OPENROUTER_API_KEY= RCP_TOKEN= .venv/bin/python -m pytest tests/v2/ -q --testmon --no-cov -n auto --dist=loadfile

# Run full local tests (parallelized, deterministic selection)
test-full:
    .venv/bin/python -m pytest tests/v2/ -q -n auto --dist=loadfile -m 'not live_provider and not llm_integration'

# Run the full V2 suite in Linux with locked dependencies and no upstream access.
test-docker:
    docker build -f tools/image/Dockerfile.test -t gme-test:local .
    docker run --rm --network none gme-test:local

# Run tests with coverage
test-coverage:
    .venv/bin/python -m pytest tests/v2/ --cov=git_metadata_extractor --cov-report=html --cov-report=term -m 'not live_provider and not llm_integration'

# Run specific test file
test-file FILE:
    .venv/bin/python -m pytest {{FILE}} -v

# Run real-provider LLM integration tests only
test-llm-integration:
    .venv/bin/python -m pytest tests/v2/test_llm_repository_agent.py -m llm_integration -v

# Run tests in watch mode (requires pytest-watch)
test-watch:
    ptw tests/v2/

# Run Phase 8 preflight connectivity checks against live providers
preflight-live:
    python scripts/v2/check_provider_connectivity.py

# Capture sanitized live provider snapshots and promote them into the live fixture namespace
capture-live:
    python scripts/v2/capture_provider_snapshots.py --promote-to tests/v2/fixtures/providers/live_snapshots

# Run opt-in live provider smoke tests
test-live:
    .venv/bin/python -m pytest tests/v2/test_live_provider_connectivity.py -m live_provider -v

# Generate committed v2 Pydantic models from strict schemas
# Generate Pydantic models from the SHACL shapes (needs ontology-prepare)
ontology-models-generate:
    python scripts/v2/prepare_ontology.py
    python scripts/v2/generate_from_ontology.py

# Fail if the generated models have drifted from the shapes (for CI)
ontology-models-check:
    python scripts/v2/prepare_ontology.py --check
    python scripts/v2/generate_from_ontology.py --check

# Check out the pinned ontology submodule and apply ontology/patches/
ontology-prepare:
    git submodule update --init --recursive vendor/open-pulse-ontology
    python scripts/v2/prepare_ontology.py

# Verify the ontology is prepared without modifying it (for CI)
ontology-check:
    python scripts/v2/prepare_ontology.py --check

v2-models-generate:
    PYTHONPATH=. .venv/bin/python scripts/v2/generate_v2_models.py

# Check committed v2 generated models are in sync with strict schemas.
# Uses `python` (PATH-resolved) so the recipe works in CI — where
# `setup-python` installs into the runner env, no `.venv/` — as well as
# in the devcontainer where `.venv/bin` is on PATH after activation. CI
# invokes this recipe via `just v2-models-check`.
v2-models-check:
    PYTHONPATH=. python scripts/v2/generate_v2_models.py --check

# Run LLM repository agent end-to-end with real GIMIE context (no server needed)
# Usage: just v2-run-repo-agent sdsc-ordes/gimie
v2-run-repo-agent REPO:
    PYTHONPATH=. .venv/bin/python scripts/v2/run_llm_repository_agent.py {{REPO}}

# Run LLM repository + person agents (stages: context_gather -> repo_agent -> person_agents)
# Usage: just v2-run-repo-and-persons sdsc-ordes/gimie
v2-run-repo-and-persons REPO:
    PYTHONPATH=. .venv/bin/python scripts/v2/run_llm_repo_and_persons.py {{REPO}}

# Run full 7-stage LLM repository debug pipeline
# (context -> repo -> persons -> orgs -> articles -> memberships -> contributions)
# Usage: just v2-run-repo-persons-and-orgs sdsc-ordes/gimie
v2-run-repo-persons-and-orgs REPO:
    PYTHONPATH=. .venv/bin/python scripts/v2/run_llm_repo_persons_and_orgs.py {{REPO}}

# Alias for the full 7-stage LLM repository debug pipeline + link verification
# Usage: just v2-run-repo-full-llm sdsc-ordes/gimie
v2-run-repo-full-llm REPO:
    PYTHONPATH=. .venv/bin/python scripts/v2/run_llm_repo_persons_and_orgs.py {{REPO}} --verify-links

# ============================================================================
# Development Utilities
# ============================================================================

# Format code using black
format:
    black git_metadata_extractor/

# Format code using ruff
format-ruff:
    ruff format git_metadata_extractor/

# Lint code using ruff
lint:
    uv run ruff check git_metadata_extractor/

# Lint and fix issues automatically
lint-fix:
    uv run ruff check --fix git_metadata_extractor/

# Type check using mypy
type-check:
    uv run mypy git_metadata_extractor/

# Run all code quality checks
check: lint type-check
    @echo "All checks passed!"

# ============================================================================
# API Testing & Documentation
# ============================================================================

# Open the interactive API documentation (Swagger UI)
docs:
    @echo "Opening API documentation at http://localhost:{{PORT}}/docs"
    @if command -v xdg-open > /dev/null; then xdg-open http://localhost:{{PORT}}/docs; elif command -v open > /dev/null; then open http://localhost:{{PORT}}/docs; else echo "Please open http://localhost:{{PORT}}/docs in your browser"; fi

# ============================================================================
# Project Documentation Site (MkDocs + Mike)
# ============================================================================

# Build and preview the landing page plus /docs/ locally; rerun after edits
docs-serve:
    python scripts/docs/build_site.py
    python -m http.server 8000 --bind 127.0.0.1 --directory site

# Build project documentation and fail on warnings
docs-build:
    python scripts/docs/build_site.py

# List published documentation versions and aliases
docs-version-list:
    mike list

# Publish main through the complete GitHub Pages workflow
docs-deploy-dev:
    gh workflow run docs_pages.yml --ref main

# Rebuild a release version's docs in the archive and update the stable alias.
# A push to main already publishes its version; Pages ignores a second deployment
# of an already deployed commit, so the site shows this from the next main push.
docs-deploy-release VERSION:
    gh workflow run docs_pages.yml --ref v{{VERSION}}

# ============================================================================
# Cleanup
# ============================================================================

# Clean up Python cache files
clean-py:
    find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
    find . -type f -name "*.pyc" -delete
    find . -type f -name "*.pyo" -delete
    find . -type f -name "*.egg-info" -exec rm -rf {} + 2>/dev/null || true

# Clean up test artifacts
clean-test:
    rm -rf .pytest_cache htmlcov .coverage

# Clean up all cache and temporary files
clean-all: clean-py clean-test
    rm -f data/api_cache.db test_output.json
    @echo "Cleaned up all cache and temporary files"

# ============================================================================
# Project Information
# ============================================================================

# Show project version
version:
    @python -c "import tomllib; print(tomllib.load(open('pyproject.toml', 'rb'))['project']['version'])"

# Show environment info
env-info:
    @echo "Python version:"
    @python --version
    @echo "\nPip version:"
    @pip --version
    @echo "\nInstalled packages:"
    @pip list | grep -E "(fastapi|uvicorn|gimie|pydantic|openai|google-genai)"

# Show project dependencies
deps:
    @python -c "import tomllib; deps = tomllib.load(open('pyproject.toml', 'rb'))['project']['dependencies']; print('\n'.join(deps))"

# ============================================================================
# Combined Workflows
# ============================================================================

# Complete development setup and start server
dev: setup serve-dev

# # Run checks and tests before committing
# pre-commit: lint test
#     @echo "✓ All pre-commit checks passed!"

# Full CI pipeline (lint, type-check, test)
ci: lint type-check test-coverage
    @echo "✓ CI pipeline completed successfully!"

# ============================================================================
# Pre-commit Commands
# ============================================================================

# Install pre-commit hooks
pre-commit-install:
    pre-commit install

# Install pre-commit hooks for commit-msg
pre-commit-install-msg:
    pre-commit install --hook-type commit-msg

# Run pre-commit on all files
pre-commit:
    pre-commit run --all-files

# Run pre-commit on staged files only
pre-commit-staged:
    pre-commit run

# Update pre-commit hooks to latest versions
pre-commit-update:
    pre-commit autoupdate

# Clean pre-commit cache
pre-commit-clean:
    pre-commit clean


# ============================================================================
# RAG indices — moved to open-pulse-sources
# ============================================================================
# All index build/refresh tooling (ingest / embed / search / serve / reset,
# the federated CLI, and the /v2/indices/* management API) lives in
# https://github.com/sdsc-ordes/open-pulse-sources — see its justfile.
# The extraction service requests records over HTTP; only sources opens
# Qdrant and DuckDB stores.
