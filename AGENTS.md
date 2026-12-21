# Agent Operating Guide for git-metadata-extractor

Operating contract for autonomous and semi-autonomous coding agents working
in this repository. Goal: safe, reproducible contributions with minimal
human back-and-forth.

## Workspace and branches

`AGENTS.md` is the repository's agent guide; keep instructions here rather than
creating tool-specific copies. GME and the independent sources checkout under
`dev/open-pulse-sources` both use `feat/2026-11-refactor` for the current work.
They are separate Git repositories: commit each independently, keep the child
ignored by GME, and never stage it as a nested repository or submodule.

The entire root `dev/` directory is Git-ignored and local-only. Keep maintained
documentation in `docs/`, reusable commands in `scripts/`, and tests in `tests/`.
Never make a clean checkout depend on development scratch files. Ignoring
`/dev/` does not ignore `scripts/dev/` or `tests/dev/`.

Keep work local unless publication is explicitly requested. The exact tested
sources revision/version lives in `config/services/sources.lock.json`, not in
the shared branch name. After committing changes in sources, update that lock
deliberately and validate the pairing; even a documentation commit changes the
revision checked by `just sources-check`. Publishing sources must precede remote
CI fetching its revision. See `docs/cross-repo-contract.md` for release order.

Text files are LF in the repository and in every working tree, Windows
included: `.gitattributes` overrides Git for Windows' `core.autocrlf=true`,
because the Linux devcontainer shares the checkout and the byte-for-byte checks
compare LF. CSV data is `-text` and keeps its bytes. A checkout made before the
rule keeps CRLF files until Git rewrites them; on a clean tree,
`git rm -r --cached -q . && git reset -q --hard` does that. The rule covers
this repository only, not the sources checkout or the ontology submodule.

## Shared Claude Code setup (`.claude/`)

`.claude/settings.json`, `.claude/skills/` and `.claude/README.md` are
checked in for the whole team; everything else under `.claude/` (notably
`settings.local.json`) stays ignored. The skills are thin wrappers: their
behaviour lives in `scripts/` and is tested in `tests/`, so the same commands
work without Claude.

| Skill | Purpose | Script |
|---|---|---|
| `gme-dev-instance` | local API with reload; mock providers, or live APIs + GIMIE sidecar | `scripts/dev/instance.py` |
| `gme-prod-instance` | preflight/up/EPFL Graph fill/verify/down of `tools/deploy/docker-compose.yml` | `scripts/dev/instance.py preflight` |
| `gme-explain-ontology` | HTML explainer of the prepared ontology (layers, shapes, merge policy); `--docs` writes the published copy | `scripts/explain/ontology_page.py` |
| `gme-explain-data` | HTML explainer of one `/v2/extract` response | `scripts/explain/data_page.py` |
| `gme-prepare-commit` | scope, hooks, ruff, path-driven CI gates, secret scan, review, trailer-free message | `scripts/dev/prepare_commit.py` |
| `gme-prepare-release` | version choice, CHANGELOG, sources pairing, gates, bump, exact release-notes preview; publishes only when asked | `scripts/dev/prepare_release.py` |
| `gme-update-architecture` | bring the C4 explorer in `docs/architecture/explorer/` and the architecture docs up to date: anchor drift, changed files, relink, rebuild with the c4-model-agentic-plugin, verify | `scripts/docs/architecture_explorer.py` |

- **No attribution.** Commits and PRs carry no `Co-Authored-By` trailer or
  generated-by footer; `settings.json` sets `attribution` to empty strings (and
  the legacy `includeCoAuthoredBy: false`). Keep it that way when editing the
  shared settings, and keep machine-specific paths and permissions in
  `settings.local.json`.
- **Instances.** `instance.py` loads `.env` like `just` does (process
  environment wins, mode overrides win over both), generates a throwaway API
  token per dev instance, keeps per-mode caches under `.cache/dev-instance/`,
  and never prints a token. Mock mode always serves the `octocat/Hello-World`
  fixture. `V2_USE_MOCK_PROVIDERS` defaults to `true` in code, so preflight
  warns when a production stack would serve fixtures.
- **Commit preparation** judges ruff against HEAD (only introduced violations
  fail; legacy files are formatted per changed hunk, never whole) and skips
  the two ruff pre-commit hooks, which rewrite whole files. Their
  `ruff-pre-commit` rev must equal the `ruff==` pin in the `dev` extra
  (`tests/dev/test_prepare_commit.py` checks it). The helper never stages or
  commits; the skill commits only when asked, by explicit path, and never
  pushes.
- **Releases** are cut by a push to `main` carrying a new `pyproject.toml`
  version: `publish_image_in_GHCR.yaml` publishes the `<version>` and `latest`
  images and creates the `v<version>` release and tag from that version's
  CHANGELOG section. A merge to `main` without a bump overwrites the published
  version's image. The same push publishes that version's docs and moves
  `stable` (`docs_pages.yml`). Pages keeps one deployment per commit, so a docs
  run on the release tag is ignored; `just docs-deploy-release` only rebuilds a
  version in the archive. The notes are the literal
  `## [<version>]` section; `prepare_release.py notes` previews them, and a
  `tests/dev` test runs the workflow's awk program against that preview.
- **Explainer pages** are generated artefacts under the ignored `data/explain/`.
  One exception: the docs publish the ontology page from
  `docs/architecture/ontology/index.html`, written by `just docs-ontology`
  without a timestamp. A test fails while it is stale, so regenerate it with
  any change to the ontology pin, `ontology/patches/` or `merge.yaml`.
  Data pages contain personal data from public sources: never commit or
  publish them without the owner's agreement.
- On a Windows host, call the scripts with `.venv-win/Scripts/python.exe`;
  `just` recipes assume bash and the devcontainer's `.venv/bin`.

## Scholarly source selection

`source_mode=direct|snapshot` selects the scholarly provider backend per
extraction/profile; `V2_SOURCE_MODE` supplies the default (`direct`). GitHub
collection remains live. Snapshot mode is strict: never silently fall back to
live scholarly APIs, browser/search tools, or their cached results. Rete files,
query mappings and execution belong exclusively to sources; GME uses its
authenticated `/v2/snapshots/*` HTTP endpoints. See `docs/snapshot-sources.md`.
The manifest is read before pipeline-cache lookup, and observed dataset
identities feed run reports and substrate provenance. Preserve those identities
when adding caches; individual LLM verdict caching is disabled in snapshot mode
until historical snapshot observations can be replayed. Missing or conflicting
dataset identity must prevent caching an extraction as a complete result.

`V2_INFOSCIENCE_SOURCE_MODE=snapshot` reads Infoscience alone from its snapshot
in a direct-mode extraction; ROR and ORCID stay live. It follows the same rules
for that one source: the shared `SourcesClient` carries
`snapshot_providers={"infoscience"}`, the composition binds
`SnapshotInfoscienceProvider` and never a live fallback, the cache identity and
manifest fingerprint partition the pipeline cache, verdict caching is off, and
the Infoscience output's `prov:used` names the observed snapshot. Responses
still say `source_mode: direct`; the run report's `source_snapshots` lists
Infoscience. The snapshot adapter also searches a person as "Last, First",
the order Infoscience stores, because sources matches a query whole.

The scholarly catalog tools (`list/inspect/search/query_scholar_snapshot(s)`)
also expose the imported remote Rete inventory to snapshot-mode LLM agents and
hybrid refiners. Sources owns `config/scholar-snapshots.json` and its upstream
metadata; GME uses only authenticated HTTP. Discovery is not record-use evidence.
Actual queries carry both the observed Rete file identity and original upstream
dataset/export metadata. Preserve the `ExtractionRun prov:used SourceSnapshot
prov:wasDerivedFrom prov:Entity` chain, keeping export dates and rebuild
timestamps separate; file metadata (format, engine, HTTP validators) stays in
the run report, never in a `schema:additionalProperty` bag. Remote artifact
queries are never pipeline cached without revalidating their identities;
snapshot LLM/hybrid lookup bypasses that cache. See `docs/snapshot-sources.md`
and ontology patch 10.

Refiner entrypoints use `agents/llm/refiners/input_budget.py` to bound initial
evidence, tool returns and accumulated model history. Keep identities and source
descriptors complete, mark evidence selection explicitly, and observe provider
results before selecting what the model sees. New refiners must use
`run_refiner_prompt`; see `docs/v2-pipeline.md` for the `V2_REFINER_*` controls.
Source query caching/concurrency belongs to sources, not the extractor.

## What this tool is

A FastAPI service that turns a GitHub URL (repository / user / org) into
JSON-LD in the **Open Pulse Ontology v3 canonical shapes** by default, using a
v2.1.2-shaped internal intermediate. The service runs the
input through a multi-stage pipeline that combines deterministic rules,
provider lookups (GitHub REST, ROR, ORCID, Infoscience), and optional LLM
agents to produce a graph of `schema:SoftwareSourceCode`,
`schema:Person`, `org:Organization`, `org:Membership`,
`pulse:Contribution`, and `schema:ScholarlyArticle` entities.

The legacy v1 API was **removed in 3.0.0** (repo-split release). All work
targets V2 under `git_metadata_extractor/`; `docs/migration-v1-to-v2.md` maps the removed
endpoints for old consumers.

## Code map

```
git_metadata_extractor/
  app.py                         # FastAPI app: mounts the /v2 router + /docs UI
  api/                           # the /v2 HTTP surface (URL prefix is /v2 — public contract)
    _router.py                   # the single APIRouter
    _helpers.py                  # env gates, stage constants, app-state resolution
    extract.py                   # GET/POST /extract + _run_extract_job (job lifecycle)
    auto_ingest.py               # opt-in HTTP indexing-job submission to sources
    jobs.py                      # /jobs/{id}, cancel, /crawl
    system.py                    # /cache/clear, /health
  jobs.py                        # async job store backing POST /v2/extract
  services/extraction.py         # execute_extraction: pipeline-cache lookup, agent
                                 #   plan, the post-agent chains, response assembly
  config.py                      # config knobs
  dependencies.py                # provider wiring, cache resolver
  log_context.py                 # request-id logging context
  observation/query_log.py       # per-request external-query log

  agents/                        # production runtimes only
    models.py                    # AgentResult, ProviderSet, TypedEntityBuckets
    registry.py                  # runtime → runner table
    llm/                         # LLM-backed agents
      _payload_helpers.py        # force_server_uuid + shared post-LLM stamps
      _verdict_cache.py          # per-agent result cache
      model_config.py            # LLM provider/model profiles + credentials
      <kind>/agent.py            # per-entity LLM agents (one Pydantic AI run each)
      agent_tools/               # Tool factories (selenium, ROR, ORCID, etc.)
                                  #   *_rag.py: source-service retrieval tools
                                  #   — see docs/v2-rag-tools.md
      refiners/                  # bounded hybrid and full-LLM helpers
        <kind>/agent.py          # typed patches over existing evidence
    rule_based/
      _context.py               # shared ordered context/entity collection
      <kind>_agent.py            # deterministic counterparts (no LLM)

  providers/                     # the provider/READ layer (was "ingest" pre-split)
    cache.py                     # ProviderCache (SQLite, WAL)
    github_provider.py etc.      # github / ror / orcid / infoscience clients
                                  # *_rag.py: async HTTP retrieval adapters
    sources_service.py          # shared sources client and scoped remote metadata
    gimie_api_client.py          # gimie sidecar client (TTL → JSON-LD bridge)
    gimie_extract.py             # extract_gimie intermediate (sidecar/in-process seam)
    github_accounts/             # GitHub user/org GraphQL parsers + models
    detection/                   # GitHub URL classifier

  pipeline/
    orchestrator.py              # stage runner, fan-out concurrency, retries
    run.py                       # the post-agent sequence, as ordered chains
    runner.py                    # one Stage signature + the loop that runs them
    state.py                     # PipelineState: the value the chains thread
    stages/                      # the actual stages — see "Pipeline" below
      raw_projection.py          # flat v2 -> the v3 *raw* shapes
      canonical_projection.py    # flat v2 -> the v3 *canonical* shapes
      source_attribution.py      # which source asserted which property —
                                 #   splits one entity into one node per source
      substrate.py               # the raw layer grouped into named graphs
      extraction_run.py          # pulse:ExtractionRun + prov:SoftwareAgent

  store/                         # the WRITE layer, counterpart to providers/
    oxigraph.py                  # load quads, run SPARQL, check health
    terms.py                     # SPARQL term serialisation + the prefix table.
                                 #   The one place an injection can happen, so
                                 #   it is written and tested once

  unify/                         # store-side unification: substrate -> canonical
    policy.py                    # typed views of YAML match/merge policy
    cluster.py                   # union-find over match keys (type-agnostic)
    merge.py                     # union / select / drop, and why (type-agnostic)
    remap.py                     # rewrite refs, composite ids and selections
    provenance.py                # the decisions, as RDF-star in graph:prov
    runner.py                    # read the store, decide, write both graphs

  mapping/                       # deterministic field engine + typed config checks
    config/                      # per-source/entity YAML mappings + shared policies
    config/README.txt            # authoritative mapping/policy editing guide

  schema/                        # JSON Schemas (agent + strict) + JSON-LD context
  validation/                    # strict-schema + SHACL validators
    layers.py                    # which shape set validates which layer,
                                 #   and which layer refuses vs reports
  canonicalization/              # ID resolution, string normalisation

  experimental/                  # not production: pi terminal-agent PoC
    terminal/ terminal_subagent/ skills/

# NOTE: the RAG index layer is an independent HTTP service:
#   https://github.com/sdsc-ordes/open-pulse-sources
# Local checkout: dev/open-pulse-sources (ignored, separate Git repository).
# Providers here are HTTP clients. Index configs, DuckDB/Qdrant access,
# query embedding/reranking, ingestion and bootstrap belong to sources.
# Never import open_pulse_sources or open index files from the extractor.

tests/v2/                        # default test target
tests/contracts/                 # optional paired-service HTTP contracts + Docker fixtures
tests/dev/                       # stdlib tests: sources checkout, dev-instance,
                                  #   commit- and release-preparation helpers
scripts/dev/                     # pinned checkout, isolated Docker smoke commands,
                                  #   instance.py (dev instance up/smoke/down, preflight),
                                  #   prepare_commit.py (pre-commit checks + diff scan),
                                  #   prepare_release.py (release check/bump/notes)
scripts/explain/                 # self-contained HTML explainers (ontology, extraction)
scripts/docs/                    # Pages assembly (build_site.py) and the C4 explorer
                                  #   helper (architecture_explorer.py)
config/services/sources.lock.json # tested sources commit/version; not a Python dependency
.claude/                         # shared Claude Code settings + skills (see above)
```

## Pipeline (the actual stages, in order)

There are **two sequencers, not one** — a distinction worth holding onto,
because "add a stage" means different work in each:

1. **`PLAN_BY_TYPE`** (`pipeline/orchestrator.py:120`) — the agent-generation
   plan. Three plans, one per detected type; the orchestrator runs them with
   fan-out concurrency and retries. This is the only part that varies with the
   input kind.
2. **`execute_extraction`** (`services/extraction.py`, called from
   `api/extract.py` and local runs) — everything after the agents:
   reconciliation, ROR resolvers, validation, inference, output. A flat
   sequence of stages, not a plan object: ordered chains of
   `Stage(name=...)` in `pipeline/run.py` (e.g. `RESOLVER_CHAIN`), whose
   names are the naming source of truth — the runner derives each stage's
   warning text and log line from `stage.name`.

`/v2/extract` runs the same post-agent sequence regardless of
`agent_runtime`; the runtime selects agent implementations and gates the
`[LLM]` stages below.

**Phase 1 — agent generation (orchestrator, `PLAN_BY_TYPE`):**

```
repository:   context_gather -> repo_agent   -> person_agents -> org_agents
                             -> article_agents -> membership_agents -> contribution_agents
user:         context_gather -> person_agent -> repo_agents   -> org_agents
                             -> article_agents -> membership_agents -> contribution_agents
organization: context_gather -> org_agent    -> person_agents -> repo_agents
                             -> article_agents -> membership_agents -> contribution_agents
```

- `classify_url` runs in the API layer *before* the orchestrator, not as a
  plan stage.
- `context_summary_agent` is **not** a plan entry: it runs inside
  `context_gather` (orchestrator.py:377), LLM runtime only, and fails open
  with a warning — the pipeline continues without a compiled summary.
- The root stage per type comes from `ROOT_STAGE_BY_DETECTED_TYPE`.

**Phase 2 — post-agent sequence (`services/extraction.py`, in execution order):**

Names are the `Stage(name=...)` values of the chains in `pipeline/run.py`
(`RECONCILE` → `RESOLVER` → `REFINEMENT` → `RECONCILED` → `OUTPUT` →
`ASSEMBLED` → `PAYLOAD`), with the function where it differs. Bookkeeping
stages (`assembled_warnings`, `link_veracity_start`, `link_veracity_seconds`)
are omitted.

```
permissive_validation          per-entity permissive schema pass
llm_dedup           [LLM]      cross-bucket entity dedup + ID remap (fail-open)
reconciliation                 reconcile_entities: deterministic ID
                               canonicalisation + linkage
                               (also anonymises emails via stages/privacy.py)
resolve_company_to_ror         _company -> ROR: Membership + Org stub
resolve_bio_to_ror             bio/blog/email -> ROR: Membership + Org stub
resolve_bio_to_ror_llm  [LLM]  LLM long-tail affiliation resolver
resolve_placeholder_orgs_to_ror  upgrade placeholder Orgs to real ROR entities
llm_critic          [LLM, gated] drop-suggestion stage (off by default)
refine_with_llm     [hybrid]   whitelisted-field patches over rule-based output
guarantee_repo_author          use an existing Person owner as author, otherwise warn
validate_org_github_handles    stamp or drop @handle-named orgs using GitHub
software_project_memberships   drop Memberships in pulse:SoftwareProject orgs
                               (GitHub-only orgs; a ROR/Infoscience org loses
                               the type and keeps its members)
strict_validation              per-entity strict JSON Schema check
output_assembly                assemble_output: split graph into
                               root + related + excluded
critic_exclusions              fold critic-dropped entities into excluded
link_veracity       [LLM, gated] verify every URL via Selenium fetch + LLM;
                               on failure promote_failed_id_entities +
                               apply_link_pruning_to_assembled_output
described_by_articles [gated]  V2_DESCRIBED_BY_ARTICLES_ENABLED: each paper a
                               repository declares (pulse:describedBy) becomes
                               an article from its OpenAlex record, with its
                               citation count, count date and yearly counts;
                               fails open, leaving bare IRIs
validate_articles              drop placeholder/sentinel-DOI articles
author_class_validation        validate_author_classes: drop schema:author refs
                               whose target is missing or not a schema:Person
                               (SHACL class shape)
ownership_check                validate_ownership: strip mismatched pulse:owns
owner_inference                infer_owners: stamp pulse:owns / pulse:ownedBy
                               from handles; coerces bare-login strings (e.g.
                               "luzpaz") to {"@id": "https://github.com/luzpaz"}
                               so SHACL never sees a <file:///CWD/...> URI
inverse_consistency            validate_ownership again — catches inverse
                               edges that owner_inference just added
prune_dangling_refs            drop refs whose target left the graph
github_handle_parents          infer_github_handle_parents: fuzzy-search ROR for
                               each github org's parent; add ROR org entities,
                               stamp unitOf
org_relationships   [LLM]      whole-graph LLM call to refine unitOf edges
org_unit_inference             infer_org_units: deterministic name-token
                               fallback for unitOf
demote_github_props_to_units   move github-only props off ROR-identified orgs
fork_parent_stubs              emit_fork_parent_stubs: materialise the
                               upstream repo of a fork
software_project_memberships_guard  drop any Membership still in a
                               pulse:SoftwareProject org, with a warning
article_source_org_inference   attribute articles to a source org
rule_based_disciplines         deterministic discipline selection from EPFL
                               Graph source facts (repository root)
concept_tagging     [gated]    EPFL Graph concepts/keywords/disciplines from
                               README + GitHub description onto the root repo
                               as internal _concepts/_keywords/_disciplines
                               (off by default: V2_CONCEPT_TAGGING_ENABLED)
jsonld_build                   build_jsonld_output: v2-shaped JSON-LD graph;
                               strips redundant pulse:ror from any
                               org:Organization whose @id is already the ROR
                               (closed-shape violation fix)
substrate_projection [gated]   project the SAME intermediate into the v3 raw
                               shapes, grouped into one named graph per
                               pulse:ExtractionOutput (one platform's slice of
                               one run). Must run before canonical_projection,
                               which overwrites the intermediate both read
                               (off by default: V2_SUBSTRATE_ENABLED)
canonical_projection           project the graph into the v3 canonical shapes
                               and swap in the generated @context; the v2 graph
                               above becomes an internal intermediate
                               (V2_CANONICAL_OUTPUT_ENABLED, default true)
shacl_gate                     SHACL validation — warning-only (see below).
                               Validates against the v3 canonical shapes when
                               the projection ran, the v2.1.2 bundle otherwise
extraction_run                 describe this run as a pulse:ExtractionRun +
                               prov:SoftwareAgent, returned beside `output`
substrate_write     [gated]    fold the run descriptor into the substrate's
                               meta graph and POST the quads to Oxigraph.
                               Last, because the run descriptor only exists
                               once extraction_run has run
                               (V2_SUBSTRATE_ENABLED + V2_SUBSTRATE_STORE_URL)
compute_stats                  response counters/timings (not a Stage: called
                               by services/extraction.py after the chains)
```

Verify this list against the code before trusting it — it was reconstructed
from `PLAN_BY_TYPE` and the stage chains in `pipeline/run.py` on
2026-12-02. A published, human-facing version lives in
[`docs/v2-pipeline.md`](docs/v2-pipeline.md).

**Gates:**

- Stages tagged `[LLM]` only run in `agent_runtime=llm`.
- `link_veracity` is `[LLM]`-only too: in `agent_runtime=rule_based` it is **always skipped** (rule-based mode is guaranteed LLM-free).
- `agent_runtime=hybrid` runs rule-based generators and bounded `refine_with_llm`. Separate LLM-assisted bio-affiliation and GitHub-parent resolution are full-LLM-only. Refinement uses typed patch contracts and acceptance checks for people, organizations, repositories and memberships; `pipeline/stages/refine_with_llm.py` defines the current accepted fields and rescue/link logic. LLM-only stages (`llm_dedup`, `llm_critic`, `link_veracity`, `org_relationships`) remain skipped. `V2_HYBRID_REFINER_ENABLED` gates the refiner (default `true`); the observed run report is the source of actual execution outcomes.
- `llm_critic` is **off by default**. Set `V2_APPLY_CRITIC_PRUNING=true` to enable (LLM mode only).
- `link_veracity` is **on by default in LLM mode**. Set `V2_LINK_VERACITY_ENABLED=false` to skip even in LLM mode (recommended for batch runs).
- `substrate_projection` / `substrate_write` are **off by default**. Set
  `V2_SUBSTRATE_ENABLED=true` to project the raw layer; the write additionally
  needs `V2_SUBSTRATE_STORE_URL`. With the flag on and no store URL the
  substrate is projected and returned but stored nowhere — the useful middle
  state for inspecting the layer. Both fail open: an unreachable store costs a
  warning, never the graph.
- `concept_tagging` is **off by default**. Set `V2_CONCEPT_TAGGING_ENABLED=true` to opt in. Backends are pluggable via `V2_CONCEPT_TAGGING_BACKEND` ∈ {`epfl_graph` (default, calls graphai), `wikipedia` (credential-free MediaWiki opensearch), `llm` (pydantic-ai)}. Stamps `_concepts` / `_keywords` / `_disciplines` as internal `_*` metadata (stripped before JSON-LD output and strict validation). Optional OpenAlex enrichment per discipline via `V2_CONCEPT_TAGGING_OPENALEX_RELATED_ENABLED=true` (publications, people, units). Full reference at [`docs/concept-tagging.md`](docs/concept-tagging.md).

**Hallucination guards baked into agents:**

- `force_server_uuid` overwrites whatever UUID the LLM emitted with a server-generated one in `identifiers.uuid` only — never as a top-level field (additionalProperties violations).
- Repository agent post-LLM: stars/forks from GitHub REST (deterministic, not LLM-derived); `pulse:repositoryType` keyword heuristic in rule-based mode. **No discipline fallback** — both the LLM and rule-based agents leave `pulse:discipline` empty when no domain signal is found. `pulse:DisciplineShape` has no `sh:minCount`, so `[]` validates. The former `wd:Q428691` (computer engineering) catch-all was removed because it hid the absence of signal: 77% of a 441-repo batch carried it *only*.
- Contribution agent post-LLM: stamps `schema:author = target_person.id` and `pulse:contributionTo = target_repository.id` from the orchestrator's authoritative pair, regardless of what the LLM emits.
- Article agent post-LLM: drops the entity if `schema:identifier` is a placeholder DOI (`10.0000/...`) or sentinel string (`UNKNOWN`, `N/A`, `TBD`, etc.) and no `pulse:infoscienceArticleIdentifier` is present.
- Article agent (rule-based) defaults to repo-name-only Infoscience queries; opt in to the wider `include_person_queries=True` / `include_organization_queries=True` blend only when over-attribution risk is low.
- Membership agents (both rule-based and LLM): swap `time:hasBeginning` / `time:hasEnd` when ORCID returns the pair inverted, so `hasBeginning <= hasEnd` always holds.

**SHACL conformance auto-fixes (warning-only `shacl_gate`, but the graph is fixed in place):**

The SHACL gate emits violations as `result.warnings` rather than aborting,
so the responsibility for producing a SHACL-clean graph lives in the
upstream stages and agents. The four most common violations are
addressed deterministically:

1. `pulse:ownedBy` IRI shape — `infer_owners` rewrites bare-login strings
   to `{"@id": "https://github.com/{handle}"}`. Without this, SHACL
   resolves the bare token against the working-directory base URI
   (`<file:///workspaces/project/luzpaz>`) and the closed-shape check on
   `schema:Person | org:Organization` fails.
2. `pulse:ror` redundancy — `build_jsonld_output` strips the field on
   any `org:Organization` whose `@id` is already the ROR. The
   Organization shape is `sh:closed` and rejects `pulse:ror`; the
   `@id` already carries that information.
3. `Membership` date order — both membership agents swap inverted dates
   (above).
4. `schema:author` class — `validate_author_classes` filters refs whose
   target is missing from the graph or not typed `schema:Person`.
   Catches Membership / Contribution ids leaking into author lists.

**Orchestrator fanout filtering:**

- `_filter_person_work_items` skips a queued person fanout when the
  GitHub handle resolves to `type=Organization` (cached
  `provider.github.get_user(login)` lookup).
- `_filter_org_work_items` mirrors the rule for org fanouts: skips
  handles whose GitHub `type` is `User`. This prevents the 4× retry
  loop in `org_agent` for personal handles encoded into
  `org:hasMembership` composite ids.
- `_person_fanout_contexts` materialises a User-account repo owner as a
  Person when missing from `contributors` (abandoned repos, empty
  repos). Prevents the owner from leaking as a bare-string ref in
  `pulse:ownedBy` / `schema:author` with no backing entity.

## Output shape (v3 canonical, since 2026-09-08)

`/v2/extract` returns the graph in the **v3 canonical shapes**. What changed
from the v2 form:

- **Identity is a profile, not a field.** A Person's `pulse:githubUsername` is
  gone; it is now `pulse:hasProfile` → a `pulse:PlatformProfile` node carrying
  `pulse:platform` + `pulse:platformUsername`. Organizations use
  `pulse:hasOrganizationProfile` → `pulse:OrganizationProfile`. This is what
  lets one person's GitHub and ORCID identities be linked without collapsing
  them, and it is what the store-side unifier keys on.
- **Repositories are not profiles.** `pulse:platform` and
  `pulse:repositoryHandle` sit directly on `schema:SoftwareSourceCode`;
  `pulse:githubRepoStars` / `Forks` are renamed `pulse:repositoryStars` /
  `repositoryForks`.
- **Identifiers go bare**: `pulse:orcidIdentifier` is `0000-...`,
  `pulse:doi` is `10.x/y`, `pulse:repositoryHandle` is `owner/name`.
  `pulse:ror` deliberately stays a URL.
- **Articles carry a `pulse:Deposit`**, which holds `schema:datePublished` —
  `ArticleShape` has no date of its own.
- **Contributions are in the substrate** (since 2026-09-09, ontology patch 06).
They were excluded as "derived", on the premise that the pipeline computes
commit counts — it does not: `contribution_agent.py` reads GitHub's
`contributions` field, so the count is reported and belongs in the layer that
records what sources said. The canonical `ContributionShape` requires it
(`sh:minCount 1`), so with the count absent from the substrate the store-side
canonical graph had **zero** contributions while `/v2/extract` returned 46.
What is genuinely derived is the aggregate across platforms and runs, which is
the unifier's `MAX`.

**Not carried by the canonical layer**: follower counts, biographies,
  locations, avatars, a person's homepage. These are not lost from the
  ontology — `RawPlatformProfileShape` declares `pulse:followerCount`,
  `pulse:biography`, `pulse:location`, `pulse:company`, `pulse:socialLink`,
  `schema:image`, `schema:url` and more. They belong to the **raw** layer,
  which `V2_SUBSTRATE_ENABLED` now emits (see "Substrate layer" below) — so
  they are dropped from `output` but not lost when the substrate is on. The
  `affiliations` context alias is genuinely gone.

The `@context` is now generated from the SHACL shapes
(`schema/generated/context.jsonld`). The hand-written v2 context is still used
*internally* — `build_jsonld_output` reads it to decide which values serialise
as `{"@id": ...}` references, and it describes the intermediate the projection
consumes.

Measured 120/120 SHACL-conformant against `ontology-shapes-canonical.ttl` over
the 120-repo corpus. Regenerate the measurement with
`python scripts/v2/canonical_conformance.py <corpus dir>`.

## Substrate layer (opt-in, since 2026-09-09)

With `V2_SUBSTRATE_ENABLED=true`,
`/v2/extract` also returns a `substrate` field: the same extraction in the v3
**raw** shapes, grouped into named graphs.

```json
{
  "output": { "@context": {...}, "@graph": [ ... ] },
  "extraction_run": { "@graph": [ <ExtractionRun>, <SoftwareAgent> ] },
  "substrate": {
    "@context": {...},
    "@graph": [
      { "@id": "urn:pulse:output:<run>:github",      "@graph": [ ... ] },
      { "@id": "urn:pulse:output:<run>:ror",         "@graph": [ ... ] },
      { "@id": "urn:pulse:run:<run>#meta",           "@graph": [ ... ] }
    ]
  }
}
```

Four things about it are load-bearing:

- **The unit of grouping is one platform's slice of one run**, not one source.
  That comes from the shapes: `pulse:partOfRun` points at a
  `pulse:ExtractionOutput`, which carries `prov:wasGeneratedBy` → the
  `ExtractionRun` and `pulse:platform`. So `extraction_output_iri` mints the
  IRI and the grouping only has to route to it.
- **The graph IRIs embed the run id**, which is what makes the substrate
  append-only. A second run over the same repository writes beside the first
  rather than over it — "raw assertions, never rewritten" is enforced by the
  IRI, not by the writer.
- **It is a projection of the same intermediate `output` is**, not a step
  before or after it. `jsonld_build` retains a private normalized
  `state.projection_input` (excluded from serialization) for raw mappings;
  public output strips internal source facts. `substrate_projection` runs
  before `canonical_projection`; callers supplying only a flat payload still
  depend on that ordering. Raw output strips internal keys recursively.
- **The meta graph holds only the extraction's own description** — the
  outputs, the run, the agent, and each output's source snapshot. An *entity*
  there is a routing defect, and SHACL cannot see it: the raw entity shapes are
  open and require no anchor, so a stranded entity conforms perfectly while
  claiming a fact about the world is a fact about the run.
  `canonical_conformance.py --layer substrate` counts them for exactly that
  reason.

**An entity with two sources is emitted twice**, once per source, with its
properties partitioned between the copies —
`pipeline/stages/source_attribution.py`. A person resolved from GitHub to an
ORCID iD had recorded the ORCID as something GitHub said; now the iD sits in
the `:orcid` slice and the GitHub-described properties stay in `:github`. The
table is deliberately short (`pulse:orcidIdentifier` → ORCID, `pulse:ror` →
ROR, profile references → each profile's own platform): a property with no
entry stays on the anchor slice, so a single-source entity projects exactly as
it did. Same `@id` in two graphs is the substrate's normal shape — two runs
over one repository already produce it — and `unify.cluster` collapses them by
IRI without a vote.

The attribution is derived from **identity evidence on the projected node**,
not from an observation of which provider call produced which value. When an
LLM agent reads an ORCID RAG hit and writes the name it found into
`schema:name`, nothing in the payload records that, and the name stays on the
anchor slice.

**Each output names the source version it read** — `prov:used` →
`pulse:SourceSnapshot`, from ontology patch 08. `ExtractionOutputShape` is
`sh:closed` over three properties, so until that patch an output could say
*which* source answered but never *which version of that source's data*, which
is the difference between reproducing a result and merely re-requesting it. The
snapshot carries `schema:softwareVersion` — the remote sources service build observed during the extraction;
no locally installed library version is consulted — and its IRI embeds that version, so two runs a
month apart against one build share a snapshot while producing different
outputs.

**GitHub gets no snapshot**, deliberately: its entity data comes from the live
REST API, so a library version there would claim a reproducibility the data does
not have. A source with no version gets no snapshot rather than one asserting
only what `pulse:platform` already says — `policies/ontology.yaml` under the
mapping config owns `index_backed_platforms` (`raw_projection._INDEX_BACKED`
reads it), and patch 07 added the six enumeration members it needed
(`pulse:OpenAlex`, `pulse:ETHZResearchCollection`, `pulse:SNSF`,
`pulse:RenkuLab`, `pulse:SWISSUbase`, `pulse:EPFLGraph`). DuckDuckGo is excluded
on purpose: a search engine is a discovery mechanism, so it cannot legitimately
anchor an output. The EPFL Graph was excluded on the same reading until
2026-09-23 — it supplies discipline vocabulary — but it also holds EPFL person,
unit and publication records keyed by sciper, and that is entity data this
service can attribute, so for those it is a source of record like any other.

**Each output says how its source answered** — `pulse:retrievalStatus`, from
ontology patch 11: `pulse:AnsweredRetrieval`, `PartiallyAnsweredRetrieval`,
`RefusedRetrieval` or `SkippedRetrieval`. `pipeline/stages/retrieval_status.py`
derives it from the request's evidence trace, and the `retrieval_status` block
of `policies/ontology.yaml` maps each provider service to its platform. A
`ProviderNotFoundError` is an answer ("no such record"), a rate limit, a
permission error or any other failure is a refusal, and an LLM tool's
unsettled `attempted` record counts as neither. Every platform the run asked,
and GitHub, ORCID, ROR and Infoscience always, gets an output in the meta
graph even when it holds no entity. That is what tells "Infoscience refused"
apart from "Infoscience has no record". An output with no status (built outside
a request, or stored before the patch) claims nothing and never licenses a
withdrawal.

Measured over `data/corpus/baseline` (119 runs): **119/119 conformant** against
`ontology-shapes-raw.ttl` with **zero stranded entities**, 346 flat nodes →
1,163 raw nodes across 2-5 named graphs per run — against 954 nodes and 2-4
graphs on the same corpus before per-source attribution, the rest being the
snapshot nodes. (The 434 → 1,021 figure recorded on 2026-09-09 was measured on
a different corpus directory.) Regenerate with:

```bash
python scripts/v2/canonical_conformance.py <corpus dir> --layer substrate
```

**A pipeline-cache hit writes nothing to the store.** The cache-hit branch in
`services/extraction.py` returns the stored response before the stage chain runs, so
`substrate_write` never executes — and the replayed `substrate` field carries
the *original* run's graph IRIs. That is consistent with `extraction_run`
(provenance records when the data was produced, and a cache hit produced
nothing new), but it means accumulating a corpus into the store needs
`V2_PIPELINE_CACHE_ENABLED=false`, or `refresh` per request. A cached URL will
otherwise look extracted and be absent from the store.

`V2_SUBSTRATE_STORE_URL` additionally POSTs each run's quads to Oxigraph
(`gme-oxigraph` in `tools/deploy/docker-compose.yml`). One request per run:
`POST /store` with **no** `graph` parameter and an N-Quads body dispatches each
quad to the graph its fourth term names. Adding `?graph=` would silently
retarget every quad into a single named graph — the whole layer collapsed, and
still a 204.

## Unification (opt-in, since 2026-09-09)

The substrate accumulates one named graph
per `(platform x run)`; the unifier reads all of it, collapses records that
describe the same entity, and writes `urn:pulse:graph:canonical`.

```bash
# report what unification would do, touching nothing
python scripts/v2/unify.py http://localhost:7878 --dry-run

# do it
python scripts/v2/unify.py http://localhost:7878
```

A script rather than an endpoint: the query/provenance API is phase 7, and
`unify.runner.unify_store` is the entry point either way.

**Split as the architecture doc specifies** — a type-agnostic layer plus a thin
per-type resolver, which is the only part that varies:

| Module | Varies by type? | Job |
|---|---|---|
| `policy.py` | **yes** | match keys, id promotion, per-property disposition |
| `cluster.py` | no | union-find over the keys |
| `merge.py` | no | union / select / drop, and a `Selection` explaining each choice |
| `remap.py` | no | rewrite references and composite ids after a rename |

**Extraction keeps its own identity resolution.** The decision (2026-09-09) is
that the unifier writes *beside* `canonicalization/id_resolution.py` rather
than replacing it: same `ORCID -> ROR -> handle -> urn:pulse:{uuid}` priority
on both sides, so they agree wherever they saw the same evidence, and
`pulse:samePersonAs` / `pulse:sameOrganizationAs` bridge the divergence where
the unifier saw more. That keeps `/v2/extract`'s contract intact and makes
ontology patch 02 load-bearing for the first time.

**Three dispositions, and the interesting one is not `SELECT`:**

- `UNION` — accumulate. `pulse:owns`, `org:hasUnit`, `pulse:hasProfile`. This
  is where the value is: EPFL's ten units are scattered across ten runs and
  only the union knows it has ten.
- `SELECT` — one winner, with the losers and the rule recorded for the
  provenance writer. `schema:name`, `pulse:ror`, `pulse:doi`.
- `MAX` / `MIN` — an extremum, for a value that is neither accumulated nor
  chosen. `pulse:contributionCount` is GitHub's *running total* for a person
  on a repository, so two runs a week apart report 40 then 43 — **not** 40 and
  3 more, which is why this is not a `SUM`. `pulse:firstContributionDate` is
  `MIN`, `lastContributionDate` is `MAX`.
- `PER_RUN` — never reaches canonical. `pulse:partOfRun` is the substrate's
  anchor and differs per run *because* that is its job.

The dispositions **cannot be read off the shapes**: 45 of 78 canonical
properties carry no `sh:maxCount`, and among them `schema:name` is
semantically single while `pulse:owns` is genuinely many. So mapping config
`policies/merge.yaml` declares the dispositions, `unify/policy.py` exposes them,
and `tests/v2/test_unify_policy.py` guards the policy
against the real TTL — no capped property may be `UNION`, and every uncapped
one must have an entry. Exactly one property is *shape-dependent*
(`schema:author`: capped on `pulse:Contribution`, unbounded on articles and
repositories), which is why `single_valued_for(entity_type)` reads the
generated per-type cap sets rather than a global set.

**Measured over the 119-run corpus:** 670 records from 185 substrate graphs →
633 clusters, **16 cross-run**, 0 renames, **0 contested values**. Every
cross-run difference in the real corpus is either `pulse:partOfRun` or set
accumulation — so the `SELECT` path has no corpus coverage and is tested
against purpose-built fixtures instead. `graph:canonical` comes out at 3,278
triples and **0 SHACL violations** against `ontology-shapes-canonical.ttl`, and
unification is idempotent (three passes, byte-identical).

**`graph:canonical` is replaced, not merged into.** Unification is a pure
function of the substrate, so the writer `DROP`s and rewrites it. Losing it
costs one re-run; losing the substrate — which is append-only and never
rewritten — loses data.

**A newer answer replaces an older one** (`unify/history.py`, since
2026-12-07). `runner.read_outputs` reads each output's platform, status, seeds
and harvest time: the `prov:generatedAtTime` of the snapshot it used, else its
own, else the run's `prov:startedAtTime`. Within a cluster a record is
*superseded* when a later output from the **same platform**, over the **same
seed set**, with status **answered**, also describes the entity. Values that
only superseded records asserted leave canonical and get a tombstone in
`graph:prov` (below). `MAX`/`MIN` and `PER_RUN` properties are never
withdrawn: 43 after 40 is a newer total, not a withdrawn 40. The same-seed rule
keeps a run over repository A from withdrawing the contributions to B that
`UNION` accumulated. Identity still comes from every record in the cluster.

**Contributions are never withdrawn** (decision D2, 2026-12-21). The
`kept_when_absent` list in `policies/merge.yaml` (`pulse:hasContribution`)
names `UNION` properties a newer answer cannot withdraw: GitHub's contributor
list is read to at most 300 linked accounts, GIMIE's has no completeness
metadata, so someone missing from a later list has usually dropped past the
cut-off. `unify.merge` carries those values forward from superseded records
under their own graph, and writes no tombstone. The same decision keeps a
contribution another seed's run reported, and has extraction list a fork's
contributors less its parent's (`context_gather._without_upstream_contributors`;
coverage records `fork_of` and `upstream_excluded`). The `pulse:Contribution`
entities stay only because absent entities are never withdrawn (below):
withdrawing them (D1 b) must exempt contributions too, which
`test_a_contribution_entity_a_newer_list_leaves_out_is_kept` checks.

Known limit: an entity a source stops describing altogether is never withdrawn,
because the substrate cannot yet tell "asked and found nothing" from "never
asked" at the level of one entity.

**Recency beats completeness for values that drift.** For the
`recency_properties` in `policies/merge.yaml` (`pulse:repositoryStars`,
`pulse:repositoryForks`, `schema:name`, `schema:license`, `schema:description`)
the value with the latest harvest time wins, with rule `latest-observation`.
Other `SELECT` properties still prefer the most complete record. Two different
values at the same latest time, or from equally complete records, are recorded
with rule `tie` and decided by a stable order, so the choice is reproducible
and visibly arbitrary.

## Provenance (`graph:prov`, since 2026-09-09)

A value the unifier *chose* is a derived
fact — not what any one source said, but what was decided among what several
said. `unify/provenance.py` records the decision on the triple itself, as
RDF-star:

```turtle
<< <https://orcid.org/0000-0002-1825-0097> schema:name "Jane Doe" >>
    prov:wasDerivedFrom   <urn:pulse:output:run-b:github> ;
    pulse:observationKind "most-complete-source" ;
    pulse:observedOn      "2026-09-09T11:00:00"^^xsd:dateTime ;
    pulse:firstObservedOn "2026-09-01T09:00:00"^^xsd:dateTime ;
    pulse:lastConfirmedOn "2026-09-09T11:00:00"^^xsd:dateTime ;
    pulse:observationCount 2 .
```

The vocabulary and that exact shape are the pinned ontology's, not this
repo's: `ontology-definitions-provenance.ttl` documents every annotation
property with a worked `<< ?s ?p ?o >>` example *and* the query to read it
back. Nothing here invents a term.

Rules worth knowing:

- **RDF-star is store-only.** rdflib 6.3.2 cannot serialise a quoted triple and
  pyshacl 0.28.1 cannot validate one, so the writer emits `INSERT DATA` text
  through `store.update` rather than going through `substrate.to_nquads`.
  `graph:prov` is therefore never SHACL-validated and never serialised to
  JSON-LD — which is why it is not one of the shape sets. Individual *terms*
  are still serialised by rdflib (`Literal.n3()`), because escaping a
  `schema:name` that contains a quote, a brace or `<< >>` is not something to
  hand-roll over data from arbitrary repositories.
- **Derived-only.** An uncontested value is already attributed by the named
  graph it sits in, so only contested selections are recorded. The ontology's
  own example kind `"single-source"` therefore never appears.
- **Upsert, not replace** — unlike `graph:canonical`. `pulse:observationCount`
  and `pulse:firstObservedOn` are history: the writer reads them back and
  carries them forward, so a re-observation bumps the counter and keeps the
  first date. Superseded values are pruned, which discards their history —
  the "cheap corner" the cost profile chooses over a full audit trail.
- **Withdrawals are tombstones:** `<< s p o >> prov:wasDerivedFrom <the last
  output that asserted it> ; prov:invalidatedAtTime <the replacing output's
  harvest time> ; prov:wasInvalidatedBy <its run>`. Both are PROV-O terms,
  documented in the provenance definitions by patch 11. Tombstones are a pure
  function of the substrate like canonical: every pass rewrites them, so a value
  asserted again by a newer answer loses its tombstone. The prune leaves them
  alone, because a triple missing from canonical is what they record.
- **`pulse:samePersonAs` / `sameOrganizationAs` live here as plain triples**,
  not on the canonical node. The ontology says so, and the shapes require it:
  `PersonShape` is `sh:closed` and ignores only `( rdf:type owl:sameAs )`, which
  neither property is.
- **Both are `rdfs:subPropertyOf skos:exactMatch`, not `owl:sameAs`** — patch 09,
  adopting PR #170 ask #12. `owl:sameAs` licenses a reasoner to merge every
  statement of both nodes, including the per-source facts the raw layer is built
  to keep separable, so the unifier's own output would contradict the split it
  exists to serve: two profile-bearing persons linked by it carry two
  biographies and two follower counts asserted of one individual.
  `skos:exactMatch` asserts the match without the merge.
- **No `pulse:observationConfidence`.** Declared by the ontology, left empty on
  purpose: the only thing available to derive it from is the selection rule,
  which `pulse:observationKind` already states.

Verified against `ghcr.io/oxigraph/oxigraph:0.4.11` — insert, upsert with a
bumped counter, the ontology's documented read-back query, the prune, and
eight adversarial literals (quotes, backslashes, newlines, braces, a literal
`<< nested star >>`) all round-tripping. Oxigraph 0.5 stores the same insert as
an RDF 1.2 reifier rather than a quoted-triple subject, so every read and delete
goes through `annotated_triple`, which accepts both. Rerun the round trip
against each version you deploy with
`GME_TEST_OXIGRAPH_URL=<empty store> pytest -m live_store tests/v2/test_provenance_live.py`. Built against fixtures by decision:
the 119-run corpus produces **zero** contested selections, so nothing real
exercises this until a second platform is harvested.

## Validation split (phase 6, since 2026-09-09)

Three layers, three contracts, one place that knows the pairing —
`validation/layers.py`. Getting it wrong is silent in both directions:
validating the substrate against the canonical shapes reports the raw layer's
deliberate openness as violations, and validating canonical against the raw
shapes checks almost nothing.

| Layer | Shapes | Closed? | On violation |
|---|---|---|---|
| substrate | `ontology-shapes-raw.ttl` + 4 | mostly open | **report** (`V2_SUBSTRATE_VALIDATE`) |
| canonical | `ontology-shapes-canonical.ttl` + 3 | closed | **refuse to publish** |
| provenance | — | — | cannot be validated at all |

**The substrate validates one named graph at a time**, not their union —
`validation.substrate_slices`. A slice is one source's assertions, and that is
the unit the raw shapes describe: `RawPersonShape` caps `pulse:partOfRun` at
`sh:maxCount 1`, which every slice honours and the merge does not, so
flattening first reports a violation that exists only in the merge. This was
latent before per-source attribution — two *runs* over one repository produce
it too — and attribution is what made it show up. Each slice is validated with
the meta graph merged in (so `pulse:partOfRun` resolves to its
`pulse:ExtractionOutput`) plus every `rdf:type` triple in the document (so a
sideways `sh:class` reference like `pulse:owns` resolves to a target in another
slice). Types only, not the targets' properties — that is the least that lets a
reference resolve while keeping cardinality per-slice. Violations carry the
graph name, because "which source's slice is malformed" is what a reader needs
and the merged view cannot say.

**Why the severities differ.** The substrate is append-only and the only
durable copy of what a run found, so refusing a slice over one malformed entity
loses the rest of it permanently — and the raw shapes are open precisely so a
source can assert something canonical has no slot for. The canonical graph is
the opposite: a pure function of the substrate, rewritten every pass, and the
one consumers query. Refusing costs one re-run and leaves the previous valid
graph answering.

**The order is the whole point.** `write_canonical` validates *before* it
`DROP`s. Validate first and a bad pass leaves the previous graph intact;
validate after and a bad pass leaves nothing. Verified live: an invalid graph
is refused, `graph:canonical` keeps its 3 triples and still answers the query.
`unify.py --no-enforce` publishes anyway, for inspecting a broken graph; exit
code 3 marks a refusal.

**This gate is also the sufficiency check.** Each layer passing its own shapes
does not mean the substrate holds what canonical needs — the substrate was
119/119 raw-conformant while missing two things `ArticleShape` and
`OrganizationShape` require. The only way to
find that out is to build canonical *from* the substrate and validate the
result, which is exactly what this call does.

**`graph:prov` is structurally outside all of it.** pyshacl 0.28.1 cannot
target a quoted triple as a focus node, so no shape can ever apply to an
RDF-star annotation. `ontology-shapes-provenance.ttl` says so in its own
header.

Note the in-request `shacl_gate` stage stays **warning-only** and that is not
an inconsistency: there the alternative is returning nothing to a caller who
asked for a graph. Store-side, the alternative is leaving a valid graph in
place. Different trade, different answer.

## API surface

- `GET  /v2/health` — health check (open, no auth)
- `GET  /v2/graph/status` — what the accumulated store holds: graph counts,
  canonical vs provenance triples, runs, canonical entities by type
- `GET  /v2/graph/entity?iri=…` — one entity from `graph:canonical`, as a
  JSON-LD node in the same shape `/v2/extract` returns for it
- `GET  /v2/graph/provenance?subject=…[&property=…]` — for each *chosen*
  value: the `pulse:ExtractionOutput` it came from, the run that produced that
  output, the selection rule, and the observation counters. Plus the
  `owl:sameAs` identity links, which are plain triples in `graph:prov`
- `POST /v2/extract` — async job. Body: `{source_url, agent_runtime?, output_format?, include_context_summary?, include_run_report?}`. Returns `{job_id, status, status_url}`; poll `GET /v2/jobs/{job_id}`.
- `GET  /v2/jobs/{job_id}` — job status + result when complete
- `GET  /v2/extract/{full_path:path}` — synchronous extract (single repo)
- `GET  /docs` — Swagger UI with auto/manual dark-mode toggle (override persisted in `localStorage`)

**Optional run report:** `include_run_report=true` on GET or POST adds a typed
`run_report` beside `output` (inside a completed job's `result`). It observes both
sequencers, rather than deriving execution from legacy `stats.stages_completed`.
The collector and contracts live in `observation/run_report*.py`; instrumentation
must not add evidence scopes that change query/citation eligibility. Report
snapshots are opt-in and contain only property-name/count summaries. Validation
conformance is separate from stage execution. Pipeline cache hits get a fresh
reuse report identifying the original output run, without historical model cost
counted as new usage; the shared pipeline cache stores no request report.
Local `ExtractionOptions` and `run_profile` support the same opt-in. See
[the report contract](docs/v2-api-reference.md#optional-run-report) for limits.

The three `/v2/graph/*` endpoints are **new**, not a reinterpretation of
`/v2/extract` — the decision on record is *"version the endpoint rather than
reinterpret it"*, so `/v2/extract` keeps meaning "extract this URL now" and
these mean "tell me what the store knows". All three need
`V2_SUBSTRATE_STORE_URL`; without it they answer **503**, not 404, because
"nothing about that IRI" and "no store" are different answers and a caller
that cannot tell them apart will cache the wrong one.

**No endpoint accepts a SPARQL string**, and that is a security property rather
than a simplification. Oxigraph ships no authentication and its `/store`
endpoint is writable by anyone who can reach it — which is why the compose
service is not port-published — so an endpoint that proxied a caller's query
would be an unauthenticated write primitive one `INSERT` away. Every query is
fixed text with IRIs substituted through `store.terms.iri_term`, which
**refuses** anything RDF forbids in an IRIREF rather than escaping it (a bad
IRI is a 400). `test_no_endpoint_accepts_a_sparql_string` asserts it over the
whole route table, so a new endpoint with a `query` parameter fails without
anyone remembering to add a test.

`/v2/graph/provenance` cannot be JSON-LD: `graph:prov` holds RDF-star quoted
triples and the pinned rdflib cannot serialise one, so it answers with a flat
list of records built from SPARQL bindings. That is permanent, not a stopgap.
An empty `records` list means **no value on that subject was contested or
withdrawn**, not that provenance is missing — which is what every subject
answers on real data today. A withdrawn value's record carries `withdrawn_at`
and `withdrawn_by` instead of an `observation_kind`.

**Auth:** `/v2/extract` and `/v2/jobs/{id}` require
`Authorization: Bearer <API_TOKEN>` (see the `API_TOKEN` row below). `/`,
`/docs`, and `/v2/health` are open, as are FastAPI's own `/openapi.json` and
`/redoc`. The dependency lives in
`git_metadata_extractor/auth.py::verify_token`, and
`tests/v2/test_auth.py` asserts the rule over the whole route table: every
other route must run `verify_token`.

## Configuration (env vars)

| Var | Default | Purpose |
|---|---|---|
| `GME_GITHUB_TOKEN` | — | required for live GitHub provider |
| `API_TOKEN` | — | bearer token guarding `/v2/extract` and `/v2/jobs/{id}`. Fails closed: missing → 503 (no dev bypass). `/`, `/docs`, `/v2/health` stay open. Generate with `python -c "import secrets; print(secrets.token_urlsafe(32))"`. |
| `RCP_TOKEN` / `OPENAI_API_KEY` / `OPENROUTER_API_KEY` | — | one is required for LLM mode |
| `INFOSCIENCE_TOKEN` | unset | only for protected Infoscience routes |
| `SELENIUM_REMOTE_URL` | unset | enables Selenium-backed link veracity + selenium-fetch tool |
| `V2_AGENT_RUNTIME_DEFAULT` | `rule_based` | default runtime when `/v2/extract` omits `agent_runtime` |
| `V2_USE_MOCK_PROVIDERS` | `true` | swap in mock GitHub/ORCID/Infoscience/ROR providers |
| `V2_CANONICAL_OUTPUT_ENABLED` | `true` | `/v2/extract` returns the graph in the **v3 canonical shapes** — platform profiles instead of flat handles, bare identifiers, deposits. Set `false` to restore the v2-shaped output without a redeploy. See "Output shape" below. |
| `V2_DESCRIBED_BY_ARTICLES_ENABLED` | `false` | `described_by_articles`: turn each paper a repository declares into a `schema:ScholarlyArticle` from its OpenAlex work record, with a `pulse:hasCitationCount`: a `pulse:CitationCount` holding the count, the date OpenAlex reported it, and one `pulse:YearlyCitationCount` per year. Records are cached for `V2_OPENALEX_CACHE_TTL_DAYS` (default `90`); authors are capped at `V2_DESCRIBED_BY_MAX_AUTHORS` (default `25`). Sends `OPENALEX_MAILTO` / `OPENALEX_API_KEY` when set. |
| `V2_SUBSTRATE_ENABLED` | `false` | project the **raw/substrate layer**: the extracted entities in the v3 raw shapes, grouped into one named graph per `pulse:ExtractionOutput` (one platform's slice of one run) and returned as the `substrate` field beside `output`. Off by default — additive, and unconsumed until the store-side unifier. |
| `V2_SUBSTRATE_STORE_URL` | unset | Oxigraph server root, e.g. `http://gme-oxigraph:7878`. With `V2_SUBSTRATE_ENABLED` on, each run's named graphs are POSTed there as N-Quads. Unset means the substrate is projected and returned but stored nowhere. Fails open: an unreachable store adds a warning, never costs the caller a graph. |
| `V2_SUBSTRATE_VALIDATE` | `true` | validate each substrate slice against the **raw** shapes at write time. Reports, never refuses — the substrate is append-only and the only durable copy of what a run found, so losing a slice over one malformed entity is worse than keeping it. Turn off for a bulk backfill where the SHACL pass dominates. |
| `V2_SUBSTRATE_STORE_TIMEOUT_SECONDS` | `30` | HTTP timeout for the substrate write |
| `V2_LINK_VERACITY_ENABLED` | `true` | turn off to skip the link-veracity stage in LLM mode (rule-based mode skips unconditionally) |
| `V2_CONTEXT_SUMMARY_SCOUT_MODE` | `false` | upgrade `context_summary` LLM stage to scout mode: broad RAG-search toolkit (orcid/ror/infoscience/openalex/zenodo/ethz/huggingface/renkulab/snsf/epfl_graph + selenium_fetch) on top of the legacy `grep_repository_corpus` + DuckDuckGo pair, plus a structured-brief prompt with explicit People / Organizations / Articles / Affiliations / Caveats sections. Per-entity LLM agents (person, org, article, membership, contribution) automatically benefit since they already consume the `summary_markdown`. Trade-off: heavier upfront LLM call, but per-entity calls send less context and duplicate ORCID/ROR lookups across entities collapse into the scout's shared brief. |
| `V2_INFOSCIENCE_RAG_ENABLED` | `true` | enables the Infoscience RAG agent tools (Qdrant-backed semantic search + on-demand chunk/record fetch). Construction degrades gracefully when Qdrant or RCP is unreachable. |
| `V2_ETHZ_RESEARCH_COLLECTION_RAG_ENABLED` | `true` | enables the ETH Research Collection RAG agent tools (DSpace-backed sister index to Infoscience for ETHZ research outputs). Same shape: search + fetch_chunks + fetch_records. |
| `V2_HUGGINGFACE_RAG_ENABLED` | `true` | enables the HuggingFace Hub RAG search tool (collections: `hf_models`, `hf_datasets`, `hf_spaces`, `hf_orgs`). |
| `V2_OPENALEX_RAG_ENABLED` | `true` | enables the OpenAlex RAG search tool (collections: `works`, `authors`, `institutions`, `sources`, `topics`, `concepts`). |
| `V2_ZENODO_RAG_ENABLED` | `true` | enables the Zenodo RAG search tool (collection: `zenodo_records`). |
| `V2_GITHUB_RAG_ENABLED` | `true` | enables the GitHub repositories RAG provider and the LLM repository agent's `search_github_rag` tool. |
| `V2_ORCID_RAG_ENABLED` | `true` | enables the ORCID RAG search tool (entities: `persons`, `employments`, `educations`; collections namespaced by scope). |
| `V2_ROR_RAG_ENABLED` | `true` | enables the ROR RAG search tool (scopes: `epfl_ethz`, `switzerland`, `europe`, `worldwide`). |
| `V2_SWISSUBASE_RAG_ENABLED` | `true` | enables the SWISSUbase RAG search tool (collection: `swissubase_entities`; entities: `studies`, `datasets`, `persons`, `institutions`). Ingest is Selenium-driven; default scope embeds only EPFL/ETHZ/SDSC-affiliated studies. |
| `V2_RENKULAB_RAG_ENABLED` | `true` | enables the RenkuLab RAG search tool (renkulab.io). One Qdrant collection per entity type: `renkulab_projects`, `renkulab_groups`, `renkulab_users`, `renkulab_data_connectors`. The single tool searches across all four by default; the `entity_types` argument scopes to a subset. |
| `RENKULAB_TOKEN` | unset | optional; without it the indexer can still ingest public projects/groups/data_connectors and harvest users via `/search/query?q=type:User`. With it, set on `https://renkulab.io/api/data` for richer user records. |
| `V2_EPFL_GRAPH_RAG_ENABLED` | `true` | enables the EPFL Graph disciplines RAG search tool (`search_epfl_graph_disciplines`). Single Qdrant collection `epfl_graph_disciplines` over the curated EPFL Graph academic-discipline ontology (~2226 categories, depth 1..5, embeddings built from `name + canonical Wikipedia lead-section + top anchor concept names`). Wired into the repository, person, organization, and article LLM agents. Refresh with sources' `just epfl-graph-{ingest,enrich-wikidata,enrich-wikipedia,embed}`; outside the EPFL network `epfl-graph-ingest-rete` replaces `ingest` (no credentials). An empty index gives every repository no discipline. See [`docs/epfl-graph-disciplines.md`](https://github.com/sdsc-ordes/open-pulse-sources/blob/main/docs/epfl-graph-disciplines.md). |
| `EPFL_GRAPH_USERNAME`, `EPFL_GRAPH_PASSWORD` | unset | required by the `epfl-graph-ingest` recipe (the auth handshake against `graphai.epfl.ch`, EPFL network only); `epfl-graph-ingest-rete` needs neither. Not needed at runtime once the index is hydrated — `search_epfl_graph_disciplines` only hits Qdrant + RCP. |
| `SOURCES_API_URL` | unset | root of the open-pulse-sources service, which answers the RAG retrieval tools, extractor source facts and snapshot queries. Unset means no retrieval tools and the ROR resolvers skip with a warning; never an in-process fallback. Qdrant and its `INDEX_QDRANT_URL` belong to sources. |
| `V2_INFOSCIENCE_SOURCE_MODE` | `direct` | `snapshot` reads Infoscience from its sources snapshot in direct-mode extractions (strict, no live fallback; needs `SOURCES_API_URL` and the Infoscience `.rete` mounted in sources). Snapshot-mode extractions read every scholarly source from snapshots anyway. |
| `SOURCES_API_TOKEN` | unset | bearer token for sources; required when `SOURCES_API_URL` is set and must match the sources service's `API_TOKEN` |
| `V2_APPLY_CRITIC_PRUNING` | `false` | turn on to enable critic drop suggestions |
| `V2_MAX_CONCURRENT_AGENTS` | `8` | per-stage fan-out concurrency |
| `V2_PROVIDER_CACHE_PATH` | `.cache/v2/providers.db` | SQLite path for the provider+verdict+pipeline cache. Use a different path per run profile (e.g. LLM vs rule-based) for isolation. |
| `V2_PROVIDER_CACHE_TTL_DAYS` | `30` | TTL for cached entries |
| `V2_PROVIDER_CACHE_ENABLED` | `true` | when `false`, every external lookup is fresh |
| `V2_PIPELINE_CACHE_ENABLED` | `true` | when `false`, every `/extract` re-runs the full pipeline |
| `V2_QUERY_LOG_DIR` | `logs/v2_queries` | per-request external-query log destination |
| `LOG_LEVEL` | `INFO` | DEBUG/INFO/WARNING/ERROR |

Required environment **for serving requests**: `GME_GITHUB_TOKEN` and at least
one LLM credential (when LLM mode is the default).

Rules:
- Never print, log, or commit secrets.
- Never modify `.env`, `.env2`, or other secret-bearing files unless explicitly asked.
- Fail fast and report the missing variable name (no value) when a required var is absent.

## Common commands

The `justfile` is the source of truth. Prefer `just <recipe>` over ad-hoc shell.

| Recipe | Purpose |
|---|---|
| `just install-dev` | install with dev extras |
| `just setup` | install + scaffold `.env` |
| `just serve-dev` | uvicorn + auto-reload (watches `git_metadata_extractor/`) |
| `just serve-gunicorn` | gunicorn with 4 workers (production-shape) |
| `just serve-stop` | stop whatever's bound to `:$PORT` |
| `just test` | fast tests via testmon |
| `just test-full` | full deterministic test run |
| `just test-docker` | preferred full V2 check: locked Linux image, no runtime network |
| `just test-file <path>` | one file |
| `just lint` / `just type-check` / `just check` | quality gates |
| `just v2-models-generate` | regenerate Pydantic models from strict schemas |
| `just v2-models-check` | assert generated models are in sync |
| `just dev-up` / `dev-status` / `dev-smoke` / `dev-down` | background dev instance (`--mode live` for real APIs) |
| `just prod-preflight` | readiness of the Compose stack, names and statuses only |
| `just explain-ontology` / `just explain-data <response.json>` | HTML explainers under `data/explain/` |
| `just architecture status` / `relink --write` / `build` / `verify` | C4 explorer drift, line relinking, rebuild and checks (`docs/architecture/explorer/`) |
| `just prepare-commit [PATH ...] [--full]` | hooks, ruff against HEAD, the gates the paths need, secret scan; stages nothing |
| `just release-check [VERSION]` / `release-bump VERSION` / `release-notes` | release status and readiness, version + CHANGELOG bump, the GitHub Release body CI will publish |

For batch extractions over many repos: `scripts/v2/batch_extract.sh` reads
a hardcoded URL list and runs them through `/v2/extract` with configurable
parallelism. Resumable: skips repos whose result file already exists with
a non-`running` status.

For paired rule-based/hybrid quality checks, use the 20-repository corpus at
`config/benchmarks/sources-20.json` with
`python -m git_metadata_extractor.experiments benchmark --include-run-report`.
Full commands and artifact interpretation are in `docs/sources-benchmark.md`.
`python scripts/v2/review_benchmark.py <output-directory>` reviews retained
trials offline, including nested batches. Keep live outputs/caches under ignored
`data/benchmarks/`. Preserve failures and unknown measurements; repository
identity recall and final SHACL conformance do not establish citation,
affiliation or contributor completeness. Live-provider rate limits can confound
runtime comparisons, and incomplete usage must not be reported as zero cost.

## Sources HTTP contract

The extractor does not install `open-pulse-sources` as a Python dependency.
Local development uses the independent checkout in `dev/open-pulse-sources`
and builds its image through the deploy/devcontainer Compose configuration.
The service owns all index configuration, storage and embedding operations.

- `config/services/sources.lock.json` records the tested commit/version. Run
  `just sources-setup` for a new checkout, `just sources-check` for offline
  validation, and `just sources-smoke` after building both images. Setup never
  resets existing branches or local changes. Publish the paired sources commit
  before expecting fresh machines or remote CI to fetch it.
- `.github/workflows/sources-contract.yml` gates CI and image publishing with
  ASGI contracts and isolated two-image HTTP checks; missing imports/checkouts
  must fail rather than silently skip.
- Set `SOURCES_API_URL` and `SOURCES_API_TOKEN` on the extractor. Missing or
  unreachable sources must never cause an in-process index fallback.
- `/v2/retrieval/*` preserves per-provider search/hydration/lineage contracts;
  `/v2/extractor/*` supplies bounded source facts and opt-in ingestion jobs.
  Older published sources 0.1.2 does not implement these new operations.
- Sources also serves read-only MCP at `/mcp/` on its existing port with the
  same bearer token. GME's tools and HTTP adapters remain unchanged; keep
  ontology/context/browser tools in GME and source/index operations in sources.
  See [the MCP boundary](docs/cross-repo-contract.md#sources-mcp-alongside-http).
- Source snapshots use observed remote service metadata scoped to the run;
  do not derive source identity from a locally installed distribution.
- Sources is the sole index writer and runs with one worker. Extractor
  caches/output use a separate volume; never mount shared index files there.
- `tests/v2/test_sources_boundary.py` blocks sources/storage implementation
  imports and verifies API import with those libraries unavailable.
- Keep both repositories' HTTP contract tests passing. Source changes remain
  in their independent branch; never accidentally add the nested repo to GME.

## Pipeline cache topology

Three caches share a single SQLite DB (path: `V2_PROVIDER_CACHE_PATH`):

1. **Provider cache** — gimie payloads, GitHub REST responses, ROR / ORCID / Infoscience hits. Deterministic, content-addressed. Each entry keeps the time it was fetched (`fetched_at`); a hit reports that time to the evidence trace as `gme:fetchedAt`. Rows from before the column stay `NULL`, which reads as unknown and is never estimated from the expiry.
2. **Agent verdict cache** — LLM agent results keyed on agent name + identity. Skips a repeat LLM call for a known-good payload.
3. **Pipeline cache** — full `/v2/extract` response for a given source URL.

Set `V2_PROVIDER_CACHE_PATH` to a different file per run profile (e.g.,
`.cache/v2-rule-based/providers.db` for rule-based runs) to keep them
isolated and independently invalidatable.

## Editing rules

- Keep diffs minimal and scoped to the requested task.
- Preserve existing code style, project conventions, and import patterns.
- Do not rename or move public modules unless explicitly requested.
- Do not modify secret-bearing files unless explicitly requested.
- Do not run destructive git/file operations unless explicitly requested.
- If unrelated local changes exist, do not revert them — work around them and report context.
- Commit messages and PR descriptions carry no co-author trailers or tool attribution.
- Before committing, run `scripts/dev/prepare_commit.py run <paths>` (or the
  `gme-prepare-commit` skill) on exactly the paths being committed.

## Mapping change rules

Deterministic source-to-ontology assignments live in
`git_metadata_extractor/mapping/config/`, split by source/entity and projection
contract. Read its [editing guide](git_metadata_extractor/mapping/config/README.txt)
before changing a mapping. Adapters still fetch, normalize and match records;
YAML maps prepared facts into agent payloads and maps the reconciled intermediate
into raw/canonical shapes. Graph construction, reconciliation, inference and
validation remain Python.

- Edit the relevant YAML and bump its version; do not add a duplicate Python
  field table or a repository-level config copy. Shared classification, source
  routing/attribution and merge choices belong in the typed policy YAML.
- Pydantic validates configuration; generated target models check property
  names. Strict JSON Schema/SHACL validation and semantic source fixtures still
  matter. A source's field name or datatype alone does not establish its meaning.
- Run `python -m git_metadata_extractor.mapping --check` and the affected
  mapping/agent/projection/unifier tests listed in the guide. The CLI without a
  flag prints the current inventory; `--schema` prints the editor schema.
- Restart after edits. The process caches parsed configuration and fingerprints;
  the fingerprint participates in pipeline/verdict cache keys and mapping
  evidence, but does not archive source data. Keep execution evidence separate
  from canonical fields and unifier selection provenance.

## Schema change rules

JSON Schemas live in **one** place:

    git_metadata_extractor/schema/json/{agent,strict}/{entity}.schema.json

These are the files the service opens at runtime —
`agents/models.py::load_agent_schema` and
`validation/schema_validation.py::_load_strict_schema`. Nothing copies them,
and nothing should: there were previously three copies kept byte-identical by
hand (source, a promoted set under `dev/`, and a test fixture set), and by the
time they were removed on 2026-09-08 four of the agent copies had drifted,
missing `pattern` constraints the real schemas carry. The whole test suite was
therefore asserting a laxer contract than production enforces, which hid five
invalid Person stubs per 120-repo corpus run.

After any schema edit, run `just v2-models-generate` to regenerate the Pydantic
models in `git_metadata_extractor/schema/models/`. `just v2-models-check` in CI
catches drift. The *ontology*-driven generator (`just ontology-models-generate`)
additionally emits `MODELS_BY_TARGET_CLASS` and
`SINGLE_VALUED_BY_TARGET_CLASS` per layer — the second is per-`sh:targetClass`
because exactly one canonical property has shape-dependent cardinality
(`schema:author`), and the unifier's merge policy has to honour it per type. Two invariants are enforced by `tests/v2/test_json_schemas.py`:
each schema is valid JSON Schema, and the agent (permissive) schema is a
superset of the strict schema's property names — a field strict demands but
agent omits is unreachable, since `validate_permissive` soft-drops what it does
not know about.

The check regenerates and compares **byte-for-byte**, so the codegen toolchain
is part of the contract: `datamodel-code-generator` and `ruff` are pinned
exactly in the `dev` extra. Bump them deliberately and regenerate in the same
commit — a range would let any upstream formatting change turn the gate red on
an unrelated PR.

## Identifier conventions

- **Person**: `https://orcid.org/{orcid}` when ORCID known, else `https://github.com/{login}`, else `urn:pulse:{uuid}`
- **Organization**: `https://ror.org/{id}` when ROR known, else `https://github.com/{handle}`, else `urn:pulse:{uuid}`
- **Repository**: `https://github.com/{owner}/{name}`
- **Article**: `https://doi.org/{doi}` when DOI known
- **Membership**: `{person_id}__{org_id}` composite (**double** underscore).
  A person's memberships in one organization with the same role and dates
  (none included) are merged into one. When distinct ones remain, the undated
  one (else the earliest) keeps `{person_id}__{org_id}` and each other gets
  `{person_id}__{org_id}__{start date}` (else end date, else role slug; more of
  them, then a hash, only on a clash); `identifiers["pulse:composite"]` stays
  `{person_id}__{org_id}` and the person's `org:hasMembership` lists every id.
  Never a UUID (`reconciliation.py::_rewrite_membership_identities`).
- **Contribution**: `{person_id}__{repo_id}` composite (**double** underscore)

Composites are built with `__` (see `rule_based/membership_agent.py:431`,
`contribution_agent.py:355`, `ownership_check.py:1801`,
`resolve_bio_to_ror_llm.py:209`). `_extract_composite_pair` still accepts a
single `_` when parsing, for back-compat with graphs produced before the
convention changed — never emit that form in new code.

`identifiers.uuid` is always a server-generated UUIDv4 (via
`git_metadata_extractor/agents/models.py::generate_uuid()`); the LLM never controls it.

## Internal pipeline metadata

Fields whose names start with `_` (e.g. `_person_ref` on Memberships) are
internal pipeline metadata. They are **stripped** before strict
validation, JSON-LD output, RDF serialisation, and any external
artefact. Never expose `_`-prefixed fields in API responses.

## Baseline and bounded hybrid policy (2026-12-01)

The default runtime is `rule_based`. Hybrid selects missing fields/name handles
for at most `V2_HYBRID_MAX_ENTITIES=12` existing entities under a whole-stage
`V2_HYBRID_TIMEOUT_SECONDS=60` deadline. `V2_HYBRID_EXTENDED_ENABLED=false`
keeps resolver/rescue/discovery/signals passes opt-in. All hybrid model work
belongs inside this stage; separate bio/parent LLM stages are full-LLM-only.
Refiners have at most four model requests/eight tool calls, respecting stricter
runtime limits. Timeout returns the unchanged base graph and prevents pipeline
caching; changing hybrid settings changes the cache key.

Reuse `reconcile_reconciled_identities` before strict validation and
`reconcile_assembled_identities` before projection; do not add per-producer
repair stages. Preserve conflicting identities, original UUIDs, references and
source facts. An unobserved owner must never become a fabricated Person or contribution.
Ownership inference links existing entities; unresolved targets are pruned.
Fork-parent stubs preserve the observed repository reference without inventing
a Person or authorship. A known Organization owner must never become a Person. Empty observed author lists remain in the intermediate and
produce canonical SHACL warnings because the ontology still requires an author.

## Enrichment quality contracts

- Explicit primary-paper references from fetched CFF/BibTeX/README documents
  survive as external `schema:citation` IRIs in rule-based/hybrid output even
  when metadata cannot support a valid Article node. Parsing lives in
  `parsers/project_citations.py`; the repository YAML owns the prepared-fact
  assignment. Never fabricate DOI, authors or dates to satisfy ArticleShape.
- Document-only Article recovery also requires a full valid date, an observed
  Person author and a supported Infoscience deposit URL. Preserve GitHub
  document provenance and route its deposit with the article. Incomplete
  provider hits must not suppress a complete independent document candidate.
- Organization identity and parent selection share
  `canonicalization/organization_evidence.py`. Retrieval rank or one shared
  subject word is insufficient; conflicting institutional websites reject
  name-based matches. Test ANTs and known legitimate aliases together.
- Late ROR resolvers must reuse `normalize_organization_identifiers` before
  strict validation. Preserve `identifiers.uuid` when promoting an identity.
- Hybrid organization discovery, lab detection, resolution and rescue must emit
  GitHub profile URLs in both identifier slots. Normalize accepted late facts
  without renaming referenced organization IDs; reject malformed handles.
- Late membership writers must maintain the Person's `org:hasMembership` and
  register the same accepted body in both membership collections. Reconciliation
  initially populates `reconciled.memberships`; never recreate that entity with
  a new UUID or source tag just because the entity bucket is empty. Verify strict
  validation, assembly and source-graph routing together, not only raw SHACL.
- Prune memberships with no surviving Person `org:hasMembership` inverse, even
  when their organization survives. Strict Person email validation must retain
  supported long-TLD and plus addresses; regenerate models after schema edits.
- Async agents must offload synchronous provider I/O with `asyncio.to_thread` so
  fan-out and cancellation remain responsive. Preserve request ContextVars;
  cancellation does not forcibly terminate an already running provider thread.
  The same holds for stages: `run_pipeline` calls a sync stage on the event
  loop, so a stage that uses providers is async and offloads the calls.
  `tests/v2/test_offload_provider_io.py` checks both.
- Contributor coverage is evidence, not an ontology field. Keep partial or
  unavailable results out of the pipeline cache. GIMIE completeness is unknown;
  bounded REST pagination describes linked accounts only. Do not report an
  unavailable lookup as a successful empty contributor list.
- GitHub's explicit oversized contributor-history refusal permits up to three
  advertised recent-commit pages (300 rows). Its linked authors are a partial sample, not top contributors or
  a full history. Keep counts unknown unless independently verified. Generic
  authorization, quota and Retry-After failures must not trigger this fallback.
  Stop on a failed page and preserve earlier identities and the observed error.
- Infoscience HTTP failures must propagate through the provider without caching
  empty results. Optional enrichment retains base entities with a warning;
  explicitly unavailable providers prevent pipeline-cache writes. Preserve the
  UUID lookup's 404 fallback. HTTP attempts start at least one second apart;
  pacing shares the existing total deadline. The request gate/cooldown is
  process-local, not a distributed rate limiter. Skip person searches without
  an ORCID hint or a name that the matcher could accept.
- Recover software authors only from explicit `aut` roles and checksum-valid
  ORCIDs in fetched DESCRIPTION `Author:` fields. Never evaluate `Authors@R`
  or infer software authors from paper authors. Reuse exact, unambiguous ORCID
  identities; document-derived names and identifiers belong to the GitHub
  source graph. Unsupported author identities remain warnings.
- A repository's `schema:license` follows evidence order: GitHub's SPDX
  identifier, then the SPDX identifier declared in `CITATION.cff`, then GIMIE's
  text match (`detected_spdx_id`, which can miss "-or-later"). `NOASSERTION`
  and free text never become a license IRI.
- `pulse:gitAuthorName` is the author name of the person's latest commit, read
  from the commit-bookend page already fetched, never from a model.
  `pulse:gitAuthorEmail` is deliberately not collected.
- A commit page with `rel="next"` but no `rel="last"` has an unknown total, not
  one commit: `get_commit_bookends` returns the latest date and name with
  count and first date `None`, uncached. `context_gather` asks once more for
  those after a pause and warns about any still unknown. Bookend lookups run
  `V2_CONTRIBUTOR_BOOKENDS_WORKERS` at a time, each with a copy of the
  request's ContextVars; results are applied in contributor order.
- Public Infoscience searches intentionally omit the configured bearer token;
  only explicit authenticated requests send it. A configured/valid token does
  not imply search permission. Explicit AWS WAF CAPTCHA/challenge responses
  fail with a diagnostic and cooldown; never solve or bypass the challenge.

## Reporting contract

Completion reports must include:
- Files changed
- Behaviour change
- Commands run + key results
- Risks / follow-ups

No vague "done". Reports must include verifiable evidence.

## Definition of done

- Requested scope implemented
- Relevant tests/checks passed (or blockers explicitly documented)
- No secret leakage
- No unrelated mutations
- No undocumented behaviour changes
