# V2 extraction pipeline

`/v2/extract` turns a GitHub URL (repository, user or organization) into JSON-LD
in the [Open Pulse Ontology](https://open-pulse.epfl.ch/ontology) v3 canonical
shapes, built from a v2.1.2-shaped internal intermediate. This page lists the
stages, gates, flags and output layers; the
[architecture overview](architecture/overview.md) explains the layers around it.

For an interactive view of this flow, open the [architecture explorer](architecture/explorer/index.html).

## Two sequencers

1. **Agent plan**: `PLAN_BY_TYPE` in `pipeline/orchestrator.py`, one plan per
   detected URL type, run with fan-out concurrency and retries.
2. **Post-agent chains**: ordered `Stage(name=...)` lists in `pipeline/run.py`,
   executed by `services/extraction.py` (called from `api/extract.py`).

Field mapping is separate from stage order: YAML maps prepared facts into agent
payloads and the raw/canonical projections, while fetching, matching and graph
algorithms stay in Python ([source-to-ontology mappings](architecture/overview.md#source-to-ontology-mappings)).

## Runtimes

`agent_runtime` selects the agent implementations and gates the model stages.
Omitting it uses `V2_AGENT_RUNTIME_DEFAULT` (`rule_based`).

| Runtime | Agents | Model stages |
|---|---|---|
| `rule_based` | rule-based | none; no model credentials needed |
| `hybrid` | rule-based | `refine_with_llm` only |
| `llm` | LLM | `context_summary_agent`, `llm_dedup`, `resolve_bio_to_ror_llm`, `llm_critic` (opt-in), `link_veracity`, the parent selector in `github_handle_parents`, `org_relationships` |

Concept tagging is gated by its own flag, not by the runtime. Hybrid refinement
keeps existing facts and patches missing fields, and Person names that are still
GitHub handles, on a bounded set of entities under one stage-wide deadline. Each
refiner gets at most four model requests and eight tool calls (a stricter
`V2_LLM_*` limit still wins); a timeout returns the deterministic graph unchanged.

## Agent plan

Every plan starts with `context_gather`; `ROOT_STAGE_BY_DETECTED_TYPE` picks the
root agent.

| Detected type | Root agent | Then, in order |
|---|---|---|
| `repository` | `repo_agent` | `person_agents` → `org_agents` → `article_agents` → `membership_agents` → `contribution_agents` |
| `user` | `person_agent` | `repo_agents` → `org_agents` → `article_agents` → `membership_agents` → `contribution_agents` |
| `organization` | `org_agent` | `person_agents` → `repo_agents` → `article_agents` → `membership_agents` → `contribution_agents` |

- URL classification (`classify_url`) runs before the orchestrator, not as a stage.
- `context_summary_agent` runs inside `context_gather` (`llm` only) and fails
  open: the run continues without a summary and records a warning.
- User and organization flows keep owned repositories as `pulse:owns`
  references; `V2_EXPAND_OWNED_REPOS=true` materialises them, capped by
  `V2_MAX_REPO_FANOUT_ORG` (25) and `V2_MAX_REPO_FANOUT_USER` (50).

## Post-agent stages

Chains run top to bottom. Names are the `Stage(name=...)` literals (also the log
names), with the stage function where it differs; bookkeeping steps are omitted.
Flag defaults are under [environment flags](#environment-flags).

| Chain | Stage | Runs when | Does |
|---|---|---|---|
| `RECONCILE_CHAIN` | `permissive_validation` | always | per-entity permissive schema pass |
| | `llm_dedup` | `llm` | cross-bucket entity dedup and ID remap |
| | `reconciliation` | always | `reconcile_entities`: ID canonicalisation and linkage; anonymises emails |
| `RESOLVER_CHAIN` | `resolve_company_to_ror` | `V2_RESOLVE_COMPANY_TO_ROR` | `_company` → ROR Membership + Organization |
| | `resolve_bio_to_ror` | `V2_RESOLVE_BIO_TO_ROR` | bio / blog / email → ROR Membership + Organization |
| | `resolve_bio_to_ror_llm` | `llm` (or `hybrid` + `V2_HYBRID_BIO_RESOLVER_ENABLED`) + `V2_RESOLVE_BIO_TO_ROR_LLM` | LLM long-tail affiliation resolver for persons still without a Membership |
| | `resolve_placeholder_orgs_to_ror` | `V2_RESOLVE_PLACEHOLDER_ORGS_TO_ROR` | upgrade UUID-placeholder organizations to ROR |
| `REFINEMENT_CHAIN` | `llm_critic` | `llm` + `V2_APPLY_CRITIC_PRUNING` | drop entities judged unsupported |
| | `refine_with_llm` | `hybrid` + `V2_HYBRID_REFINER_ENABLED` | bounded patches over the deterministic graph |
| `RECONCILED_CHAIN` | `guarantee_repo_author` | always | use an existing Person owner as author; otherwise keep the list empty and warn |
| | `validate_org_github_handles` | always | stamp or drop `@handle`-named organizations using GitHub |
| | `software_project_memberships` | always | drop Memberships in `pulse:SoftwareProject` organizations (people contribute to a software project, they are not its members). Only a GitHub-only organization can be one: an organization with a ROR or Infoscience identity loses the type (back to the type it had before a model set it) and keeps its members |
| `OUTPUT_CHAIN` | `strict_validation` | always | per-entity strict JSON Schema check |
| | `output_assembly` | always | split the graph into root / related / excluded |
| | `critic_exclusions` | always | add critic-dropped entities to `excluded` |
| | `link_veracity` | `llm` + `V2_LINK_VERACITY_ENABLED`, not in snapshot mode | verify URLs (Selenium + LLM); promote failed-ID entities and prune dead links |
| `ASSEMBLED_CHAIN` | `described_by_articles` | `V2_DESCRIBED_BY_ARTICLES_ENABLED`, not in snapshot mode | each paper a repository declares (`pulse:describedBy`) becomes an article from its OpenAlex record, with its citation count, the date OpenAlex reported it, and the count per year; fails open, leaving bare IRIs |
| | `validate_articles` | always | drop placeholder / sentinel-DOI articles |
| | `author_class_validation` | always | `validate_author_classes`: drop `schema:author` refs that are not a Person |
| | `ownership_check` | always | `validate_ownership`: strip mismatched `pulse:owns` |
| | `owner_inference` | always | `infer_owners`: link observed owners via `pulse:owns` / `pulse:ownedBy` |
| | `inverse_consistency` | always | `validate_ownership` again, for edges `owner_inference` added |
| | `prune_dangling_refs` | always | drop refs whose target left the graph |
| | `github_handle_parents` | always (LLM selector in `llm`) | `infer_github_handle_parents`: ROR parents for GitHub orgs, stamped as `unitOf` |
| | `org_relationships` | `llm` | whole-graph refinement of `unitOf` edges |
| | `org_unit_inference` | always | `infer_org_units`: name-token fallback for `unitOf` |
| | `demote_github_props_to_units` | always | move GitHub-only props off ROR-identified orgs |
| | `fork_parent_stubs` | always | `emit_fork_parent_stubs`: upstream repository stub, no people or authors |
| | `software_project_memberships_guard` | always | drop, with a warning, any Membership still in a `pulse:SoftwareProject` organization |
| | `article_source_org_inference` | always | attribute articles to a source organization |
| `PAYLOAD_CHAIN` | `rule_based_disciplines` | repository root | deterministic discipline selection from EPFL Graph source facts |
| | `concept_tagging` | repository root + `V2_CONCEPT_TAGGING_ENABLED` | concepts / keywords / disciplines ([concept tagging](concept-tagging.md)) |
| | `jsonld_build` | always | `build_jsonld_output`: the v2-shaped intermediate graph |
| | `substrate_projection` | `V2_SUBSTRATE_ENABLED` | raw layer; must precede `canonical_projection`, which replaces the intermediate |
| | `canonical_projection` | `V2_CANONICAL_OUTPUT_ENABLED` | v3 canonical graph with the generated `@context` |
| | `shacl_gate` | always | SHACL validation, warning-only |
| | `extraction_run` | always | `pulse:ExtractionRun` + `prov:SoftwareAgent` |
| | `substrate_write` | `V2_SUBSTRATE_ENABLED` | fold the run into the meta graph, validate, POST to Oxigraph |

`compute_stats` then builds the response counters outside the chains.

**Affiliation resolvers** run strongest signal first. Each accepted match adds a
Membership, plus an Organization stub when that ROR is not yet in the graph. A
hit needs score ≥ 0.55, an allowed organization type and either a top-2 gap
≥ 0.02 or an exact name match (constants in `resolve_company_to_ror.py`); the
LLM resolver also needs confidence ≥ 0.7 and a verbatim quote from the source.

**`shacl_gate`** never rejects the graph: violations become warnings. It uses the
v3 canonical shapes when `canonical_projection` ran, the v2.1.2 bundle otherwise.
Conformance is the upstream stages' job (`owner_inference` turns bare-login
`pulse:ownedBy` values into IRIs, `jsonld_build` strips redundant `pulse:ror`,
the membership agents swap inverted dates, `author_class_validation` drops
non-Person authors), so add the fix upstream when you add a shape.

## Output layers

- **`output`**: the v3 canonical graph, or the v2-shaped graph with
  `V2_CANONICAL_OUTPUT_ENABLED=false`.
- **`substrate`** (opt-in): the same intermediate in the v3 raw shapes, one named
  graph per `pulse:ExtractionOutput` (one platform's slice of one run). An entity
  with two sources is emitted once per source, its properties split between the
  copies; each output carries `prov:generatedAtTime` (when it was projected),
  and outputs from versioned sources name their `pulse:SourceSnapshot` via
  `prov:used`.
- **`extraction_run`**: the run as `pulse:ExtractionRun` + `prov:SoftwareAgent`,
  beside `output` rather than inside it. The agent's IRI names its version
  (`urn:pulse:agent:git-metadata-extractor:<version>`).

## Caching

Provider, agent-verdict and pipeline caches share one SQLite file
(`V2_PROVIDER_CACHE_PATH`). The pipeline cache stores the whole response, keyed
on the URL, runtime, output options, hybrid limits, canonical/substrate flags and
mapping fingerprint. A hit returns before any chain runs: nothing reaches the
substrate store and the original run's graph IRIs are replayed, so use
`V2_PIPELINE_CACHE_ENABLED=false` or `refresh` to accumulate a corpus. Responses
are not cached after failed or timed-out hybrid refinement, unavailable
providers, degraded contributor coverage, source gaps or catalog snapshot
queries; snapshot mode with `llm` or `hybrid` bypasses the cache.

## Refiner input budgets

Hybrid refiners and the LLM affiliation and parent resolvers bound their input
before each prompt (`agents/llm/refiners/input_budget.py`), counting serialized
UTF-8 bytes, including instructions, schemas and history, as a conservative
token bound. Identities and source descriptors are never truncated;
`input_selection` marks incomplete evidence, and a required identity that cannot
fit fails the refiner. Input plus output must fit the context window.

| Environment variable | Default | Meaning |
|---|---:|---|
| `V2_REFINER_CONTEXT_TOKENS` | 131072 | configured model context window |
| `V2_REFINER_INPUT_TOKENS` | 64000 | full request input ceiling |
| `V2_REFINER_OUTPUT_TOKENS` | 8192 | reserved and enforced maximum output |
| `V2_REFINER_PROTOCOL_TOKENS` | 8192 | reserve for provider framing |
| `V2_REFINER_PROMPT_BYTES` | 24000 | initial user prompt ceiling |
| `V2_REFINER_TOOL_BYTES` | 8000 | serialized result ceiling per tool call |

## Evidence limits

The pipeline reports missing evidence instead of inventing it. Paper references
from CFF, BibTeX and README survive as `schema:citation` IRIs, but a document
yields an Article only with DOI, title, full date, observed Person author and a
supported Infoscience deposit URL. DESCRIPTION authors need an explicit `aut`
role and a checksum-valid ORCID. Partial contributor retrieval is reported as a
warning (GIMIE completeness is unknown; the REST fallbacks read at most three
pages), and Infoscience failures warn instead of being cached as empty results.
Details: [enrichment fixes](enrichment-fixes-2026-11-13.md) and the
[availability follow-up](availability-fixes-2026-11-16.md).

## Run report

`include_run_report=true` adds a `run_report` with stage outcomes, retrieval
links, validator results and model usage; cache hits are labelled reuse.
`stats.stages_completed` is kept only for compatibility. See the
[report contract](v2-api-reference.md#optional-run-report).

## Environment flags

| Flag | Default | Effect |
|---|---|---|
| `V2_AGENT_RUNTIME_DEFAULT` | `rule_based` | runtime when a request omits `agent_runtime` |
| `V2_RESOLVE_COMPANY_TO_ROR`, `V2_RESOLVE_BIO_TO_ROR`, `V2_RESOLVE_BIO_TO_ROR_LLM`, `V2_RESOLVE_PLACEHOLDER_ORGS_TO_ROR` | `true` | the matching resolver stage |
| `V2_RESOLVE_BIO_TO_ROR_LLM_CONCURRENCY` | `4` | concurrent LLM resolver calls |
| `V2_HYBRID_BIO_RESOLVER_ENABLED` | `false` | also run `resolve_bio_to_ror_llm` under `hybrid` |
| `V2_APPLY_CRITIC_PRUNING` | `false` | runs `llm_critic` (`llm` only) |
| `V2_HYBRID_REFINER_ENABLED` | `true` | `refine_with_llm` (`hybrid` only) |
| `V2_HYBRID_TIMEOUT_SECONDS` | `60` | whole refinement deadline (at most 600) |
| `V2_HYBRID_MAX_ENTITIES` | `12` | entities selected for refinement (1 to 100) |
| `V2_HYBRID_EXTENDED_ENABLED` | `false` | organization resolver, rescue, discovery and repository-signal passes in the same deadline |
| `V2_LINK_VERACITY_ENABLED` | `true` | `link_veracity` (`llm` only); set `false` for batch runs |
| `V2_CONCEPT_TAGGING_ENABLED` | `false` | `concept_tagging`; backend via `V2_CONCEPT_TAGGING_BACKEND` (`epfl_graph`, `wikipedia`, `llm`) |
| `V2_EXPAND_OWNED_REPOS` | `false` | materialise owned repositories as full entities |
| `V2_MAX_CONCURRENT_AGENTS` | `8` | per-stage fan-out concurrency |
| `V2_CONTRIBUTOR_BOOKENDS_TOP_N` | `50` | contributors whose first and latest commit are looked up (two GitHub requests each) |
| `V2_CONTRIBUTOR_BOOKENDS_WORKERS` | `4` | of those lookups, how many run at once; `1` runs them one at a time |
| `V2_PIPELINE_CACHE_ENABLED` | `true` | whole-response cache |
| `V2_CANONICAL_OUTPUT_ENABLED` | `true` | `false` returns the v2-shaped graph |
| `V2_DESCRIBED_BY_ARTICLES_ENABLED` | `false` | `described_by_articles`: one OpenAlex request per 50 declared papers not in the cache |
| `V2_DESCRIBED_BY_MAX_AUTHORS` | `25` | authors kept on an article `described_by_articles` creates |
| `V2_OPENALEX_CACHE_TTL_DAYS` | `90` | how long an OpenAlex work record, and so its citation count, is reused; a DOI OpenAlex does not know is asked again after a week |
| `OPENALEX_MAILTO`, `OPENALEX_API_KEY` | unset | sent with OpenAlex requests (polite pool, metered key) |
| `V2_SUBSTRATE_ENABLED` | `false` | `substrate_projection` and `substrate_write` |
| `V2_SUBSTRATE_STORE_URL` | unset | Oxigraph root; unset means projected and returned, stored nowhere |
| `V2_SUBSTRATE_VALIDATE` | `true` | validate substrate slices at write; reports, never refuses |

Defaults are read in `pipeline/settings.py`, `config.py` and the stage modules;
full list: [`.env.example`](https://github.com/Imaging-Plaza/git-metadata-extractor/blob/main/.env.example).
