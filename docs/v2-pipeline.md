# V2 Extract Pipeline — Overview

The v2 pipeline turns a GitHub URL into a JSON-LD graph aligned with [Open Pulse Ontology v2.1.2](https://open-pulse.epfl.ch/ontology). This doc is the operator-facing tour: what each stage does, what assumptions hold across the pipeline, and where to dig deeper.

**Related:** [Architecture Overview](architecture/overview.md) for how the layers fit together · [Cross-Repo Contract](cross-repo-contract.md) for the index-layer split.

> **Two sequencers, not one.** Agent generation runs from a per-input-type
> plan in the orchestrator (`PLAN_BY_TYPE`); everything after the agents is a
> set of ordered chains in `pipeline/run.py`, executed by
> `services/extraction.py`. The stage inventory below reflects both —
> see [Stage inventory](#stage-inventory).

Field mapping is a separate concern from stage order. Source adapters prepare
facts; per-source/entity YAML maps rule-based agent payloads and raw/canonical
projections. Shared YAML policies cover source routing, classification and
unifier merging. Fetching, matching and graph algorithms remain Python. See
[Source-to-ontology mappings](architecture/overview.md#source-to-ontology-mappings)
for the workflow and the single detailed editing guide.

---

## Dependable baseline and optional enrichment

Omitting `agent_runtime` now selects `rule_based` unless the deployment explicitly
sets `V2_AGENT_RUNTIME_DEFAULT`. GitHub and scholarly retrieval remain available;
the baseline does not require model credentials.

`hybrid` adds targeted patches for missing repository/organization fields and
Person names that are still GitHub handles. Existing facts are retained. It
selects at most 12 entities, prioritizing repositories, and gives the entire
refinement stage 60 seconds. A timeout cancels async refinement and returns the
unchanged deterministic graph with a warning. Synchronous provider threads may
finish their current I/O after cancellation; their results cannot mutate the
returned graph. Each refiner is capped at four model requests and eight tool
calls (a stricter `V2_LLM_*` limit still applies).

`V2_HYBRID_EXTENDED_ENABLED=true` enables the existing organization resolver,
rescue, discovery and repository-signal passes inside that same stage deadline.
The separate bio-affiliation and GitHub-parent LLM stages now belong only to
full `llm` mode. `V2_HYBRID_REFINER_ENABLED=false` disables hybrid refinement.
Optional concept tagging remains separately opt-in.

Failed or timed-out hybrid refinement is not cached as a completed extraction.
Changes to the hybrid limits invalidate its pipeline-cache key. Existing cached
responses from before these identity/citation fixes are also invalidated.

Normalization and exact identity reconciliation are shared at the validation
and output boundaries, so late enrichment cannot leave duplicate aliases with
split membership links. Conflicting populated identifiers prevent merging;
names alone do not establish identity.

An organization owner is not a Person author. If no observed Person author is
available, the repository now retains an empty author list and a warning;
no synthetic Person or invented contribution count is added. The current
canonical ontology requires an author, so its SHACL gate will report missing
author evidence. This is an explicit completeness limitation, not fabricated
conformance. The ontology itself is unchanged.

Explicit CFF/BibTeX citation metadata and README declarations (including
`Paper_:` links) are retained before scholarly lookups. A document can supply an
Article when it contains a DOI, title, full valid date, a resolvable observed
Person author, and a supported Infoscience publication/deposit URL. An
incomplete provider hit cannot suppress that independent document evidence.
Document assertions remain attributed to GitHub, including their dependent
deposit; they do not claim a scholarly snapshot was queried.

Partial dates, unresolved authors and unsupported deposit platforms remain
explicit citation links with diagnostics. Most CFF examples in the November
benchmark still need scholarly metadata to become conformant Article nodes;
this change does not invent that metadata or extend the ontology's platforms.

## 30-second mental model

```mermaid
flowchart TB
    classDef agent fill:#e7f1ff,stroke:#3a6da3
    classDef llm fill:#fff5e6,stroke:#b07a2e,stroke-dasharray: 5 5
    classDef resolver fill:#e8f5e9,stroke:#3c7c46
    classDef validate fill:#fbe9e7,stroke:#a14a3c
    classDef output fill:#f3e5f5,stroke:#6b3a8b

    URL([GitHub URL])

    subgraph PHASE_1["Phase 1 · Orchestrator"]
        CLASSIFY[classify_url] --> GATHER[gather_context<br/>GitHub · ORCID · GIMIE · publiccode.yml · CITATION.cff]
        GATHER --> SUMMARY[context_summary_agent<br/>LLM brief]:::llm
        GATHER --> ROOT[Root entity agent<br/>repo / person / org]:::agent
        SUMMARY --> ROOT
        ROOT --> FANOUT[Fan-out agents<br/>persons · orgs · articles · memberships · contributions]:::agent
    end

    subgraph PHASE_2["Phase 2 · Reconciliation"]
        PERMISSIVE[permissive_validation]
        DEDUP[llm_dedup]:::llm
        RECONCILE[reconcile_entities<br/>canonical IDs · cross-entity refs]
        PERMISSIVE --> DEDUP
        PERMISSIVE --> RECONCILE
        DEDUP --> RECONCILE
    end

    subgraph PHASE_3["Phase 3 · Affiliation resolvers"]
        direction TB
        RC[8b · resolve_company_to_ror<br/>_company → Membership + Org]:::resolver
        RB[8c · resolve_bio_to_ror<br/>bio · blog · email → Membership + Org]:::resolver
        RBLLM[8d · resolve_bio_to_ror_llm<br/>LLM long-tail → Membership + Org]:::resolver
        RC --> RB --> RBLLM
    end

    subgraph PHASE_4["Phase 4 · Refinement"]
        CRITIC[llm_critic<br/>drop low-confidence]:::llm
        REFINER[refine_with_llm<br/>patch whitelisted fields]:::llm
    end

    subgraph PHASE_5["Phase 5 · Validation & inference"]
        SAUTHOR[guarantee_repo_author]
        STRICT[strict_validation<br/>per-entity JSON Schema]:::validate
        ASSEMBLE[assemble_output]
        LV[link_veracity<br/>Selenium fetch + LLM]:::llm
        ARTICLES[validate_articles]:::validate
        AUTHOR[validate_author_classes]:::validate
        OWNED[validate_ownership]:::validate
        INFER_OWN[infer_owners]
        PRUNE[prune_dangling_refs]
        PARENTS[infer_github_handle_parents]
        ORGREL[org_relationships<br/>LLM]:::llm
        ORGUNITS[infer_org_units]
        CONCEPTS[concept_tagging]:::llm
    end

    subgraph PHASE_6["Phase 6 · Output"]
        JSONLD[build_jsonld_output<br/>JSON-LD @graph]:::output
        SHACL[shacl_gate<br/>warning-only]:::output
    end

    URL --> PHASE_1
    PHASE_1 --> PHASE_2
    PHASE_2 --> PHASE_3
    PHASE_3 --> PHASE_4
    PHASE_4 --> PHASE_5
    PHASE_5 --> PHASE_6
    PHASE_6 --> RESPONSE([JSON-LD response])
```

Legend: solid blue = agent, green = affiliation resolver, dashed orange = LLM-gated, red = validation, purple = output.

The diagram is deliberately simplified. `classify_url` runs in the API layer *before* the orchestrator, and Phase 5 collapses a dozen inference/validation passes into one box — the full list is below.

---

## Stage inventory

Reconstructed from `PLAN_BY_TYPE` and the ordered stage chains in `pipeline/run.py` (2026-07-29). When in doubt, those two are the source of truth: each post-agent stage's name is the `Stage(name=...)` literal in its chain.

### Phase 1 — agent generation (orchestrator)

The plan **varies by what the URL points at**. `ROOT_STAGE_BY_DETECTED_TYPE` picks the root agent; the rest fan out.

| Detected type | Root agent | Then, in order |
|---|---|---|
| `repository` | `repo_agent` | `person_agents` → `org_agents` → `article_agents` → `membership_agents` → `contribution_agents` |
| `user` | `person_agent` | `repo_agents` → `org_agents` → `article_agents` → `membership_agents` → `contribution_agents` |
| `organization` | `org_agent` | `person_agents` → `repo_agents` → `article_agents` → `membership_agents` → `contribution_agents` |

All three begin with `context_gather`. Two things that look like stages but aren't:

- **`classify_url`** runs in the API layer before the orchestrator is invoked.
- **`context_summary_agent`** runs *inside* `context_gather`, LLM runtime only, and **fails open** — on error the pipeline continues without a compiled summary and records a warning. So a missing summary degrades entity quality silently rather than failing the request.

Fan-out is capped: `V2_MAX_REPO_FANOUT_ORG` (25) and `V2_MAX_REPO_FANOUT_USER` (50), and by default owned repos are emitted as `pulse:owns` references rather than materialised entities unless `V2_EXPAND_OWNED_REPOS=true`.

### Phase 2 — post-agent sequence (`api/extract.py`)

| Stage | What it does |
|---|---|
| `permissive_validation` | per-entity permissive schema pass |
| `llm_dedup` **[LLM]** | cross-bucket dedup + ID remap (fail-open) |
| `reconcile_entities` | ID canonicalisation + linkage; anonymises emails |
| `resolve_company_to_ror` | `_company` → ROR: Membership + Org stub |
| `resolve_bio_to_ror` | bio / blog / email → ROR: Membership + Org stub |
| `resolve_bio_to_ror_llm` **[LLM]** | LLM long-tail affiliation resolver |
| `resolve_placeholder_orgs_to_ror` | upgrade placeholder Orgs to real ROR entities |
| `llm_critic` **[LLM, off by default]** | drop suggestions |
| `refine_with_llm` **[hybrid]** | whitelisted-field patches over rule-based output |
| `guarantee_repo_author` | use an existing Person owner as `schema:author` when empty; otherwise report missing evidence |
| `strict_validation` | per-entity strict JSON Schema check |
| `assemble_output` | split graph into root / related / excluded |
| `link_veracity` **[LLM]** | verify URLs via Selenium + LLM; on failure promotes failed-ID entities and prunes dead links |
| `validate_articles` | drop placeholder / sentinel-DOI articles |
| `validate_author_classes` | drop `schema:author` refs that aren't a `schema:Person` |
| `validate_ownership` | strip mismatched `pulse:owns` |
| `infer_owners` | link observed owners with `pulse:owns` / `pulse:ownedBy`; normalize references without inventing people |
| `validate_ownership` *(again)* | second pass — catches inverse edges `infer_owners` just added |
| `prune_dangling_refs` | drop refs whose target left the graph |
| `infer_github_handle_parents` | ROR fuzzy-search for each GitHub org's parent; stamp `unitOf` |
| `org_relationships` **[LLM]** | whole-graph call refining `unitOf` edges |
| `infer_org_units` | deterministic name-token fallback for `unitOf` |
| `demote_github_props_to_units` | move GitHub-only props off ROR-identified orgs |
| `emit_fork_parent_stubs` | materialise a fork's upstream repository from its URL; do not infer people or authors |
| `infer_article_source_organization` | attribute articles to a source organisation |
| `concept_tagging` **[off by default]** | EPFL Graph concepts / keywords / disciplines onto the root repo |
| `tag_rule_based_disciplines` | deterministic discipline fallback |
| `build_jsonld_output` | v2-shaped JSON-LD `@graph`; strips redundant `pulse:ror`. Since the v3 flip this is an *intermediate*, not the response |
| `substrate_projection` **[off by default]** | project that intermediate into the v3 **raw** shapes, grouped into one named graph per `pulse:ExtractionOutput`. An entity with two sources is emitted once per source, its properties partitioned between the copies. Each output names the index build it read via `prov:used` → `pulse:SourceSnapshot`. Returned as `substrate` |
| `canonical_projection` | project the intermediate into the v3 **canonical** shapes and swap in the generated `@context`. This is what `output` carries |
| `shacl_gate` | SHACL validation — **warning-only**, see below |
| `extraction_run` | describe the run as a `pulse:ExtractionRun` + `prov:SoftwareAgent`, beside `output` |
| `substrate_write` **[off by default]** | fold the run descriptor into the substrate's meta graph and POST the quads to Oxigraph |
| `compute_stats` | response counters and timings |

Raw projection reads a private normalized intermediate that retains source facts
such as `_subscribers_count` and `_bio`. Public JSON-LD strips those keys (or
renames them for debug output), so it cannot supply the raw mappings. The private
copy is excluded from state serialization, and raw output removes internal keys
recursively. GitHub profile mappings run only for GitHub profiles; ORCID biography
does not become a GitHub biography. `schema:programmingLanguage` carries programming
languages; `pulse:language` is reserved for natural language.

### Why `shacl_gate` is warning-only

It reports violations as `result.warnings` instead of rejecting the graph, so conformance is the *upstream* stages' job. Four common violations are fixed deterministically rather than left to the gate: `pulse:ownedBy` IRI shape (`infer_owners`), redundant `pulse:ror` on ROR-identified orgs (`build_jsonld_output`), inverted Membership dates (both membership agents), and non-Person `schema:author` refs (`validate_author_classes`). If you add a shape, add the fix upstream — a red gate does not stop a response.

### Refiner input budgets

All hybrid refiner and affiliation/parent-resolver calls select bounded evidence
before sending a prompt. Entity refiners retain the target identity, UUID, source
tags, existing patchable values and descriptive facts; full gathered context and
relationship lists are omitted. The neighbor tool remains available for related
entities. Oversized text uses verbatim prefixes and record lists retain complete
selected identifiers. `input_selection` explicitly marks incomplete evidence;
absence from that selection must not be interpreted as a negative finding.
These selections do not modify pipeline entities or recorded source observations.

The budget counts serialized UTF-8 bytes, a conservative text-token upper bound
for byte-fallback/BPE tokenizers including the deployed GPT-OSS model. It does
not estimate tokens as characters divided by four. System instructions, output
and tool schemas, and message history are included. Each model request (including
tool rounds and retries) checks the history, with separate protocol and output
reserves. Tool results are bounded after observation, preserving observed snapshot
and upstream descriptors; source evidence/citations still refer to the original
observation. Required identities that cannot fit produce an explicit refiner
failure instead of a truncated identifier or fabricated evidence.

| Environment variable | Default | Meaning |
|---|---:|---|
| `V2_REFINER_CONTEXT_TOKENS` | 131072 | Configured model context window |
| `V2_REFINER_INPUT_TOKENS` | 64000 | Conservative full request input ceiling |
| `V2_REFINER_OUTPUT_TOKENS` | 8192 | Reserved and enforced maximum output tokens |
| `V2_REFINER_PROTOCOL_TOKENS` | 8192 | Reserve for provider framing and additional instructions |
| `V2_REFINER_PROMPT_BYTES` | 24000 | Initial user prompt ceiling, further reduced for fixed scaffolding |
| `V2_REFINER_TOOL_BYTES` | 8000 | Serialized result ceiling per tool call |

Configure the context and input ceilings together when selecting a smaller model;
input plus output must fit the context window. No window is inferred from a model
name. The conservative byte bound applies to the tokenizer family above; other
tokenizer families require a verified bound before deployment. Selection can omit
relevant evidence beyond the retained prefixes/records, and accumulated reasoning
or indispensable evidence can still exhaust the budget; such failures are reported
by the existing refiner stage. This prevents oversized requests, not provider
latency or all extraction timeouts.

In a live SciPy snapshot-mode comparison on 17 November 2026, the old
repository refiner was rejected for 299,426 input tokens against a 131,072-token
window. The bounded refiner completed successfully with 2,752 input tokens and
297 output tokens. Full extraction took 488.8 seconds before and 463.7 seconds
after in that single matched pair; both canonical and substrate graphs passed
SHACL. This verifies the oversized-prompt fix, not a general latency guarantee.
The hybrid graphs were not semantically identical: the new run omitted a
Quansight affiliation and selected a broad computer-engineering discipline.
Those decisions need accuracy review; schema conformance alone does not validate
them. The retained comparison is in
`data/benchmarks/snapshot-performance-20261117/live/`.

---

## Load-bearing assumptions

These invariants are the contract every stage relies on. Breaking one of them tends to cause silent-drop bugs that look like "the pipeline ran but the graph is empty."

### Output / RDF

| Assumption | Why it matters |
|---|---|
| Every entity emitted matches an existing SHACL shape | Strict-validation gate refuses entities outside the ontology. |
| No new predicates on existing shapes — extensions go to `gme-internal:` | The ontology is closed-world; novelty without `gme-internal:` triggers `additionalProperties` errors. |
| `schema:affiliation` is **never** emitted on `schema:Person` | Affiliation-with-evidence is modelled as `org:Membership`. Resolver stages materialise Memberships instead. |
| JSON-LD keys use short-form prefixes (`schema:name`), never full IRIs | Full-IRI keys are silently dropped by rdflib because the @context has no `@vocab` fallback. |
| Predicates whose object is a URL must declare `@type: @id` in @context | Otherwise the URL becomes an RDF literal, not an IRI node, and SPARQL queries fail silently. |

### Stage ordering

| Assumption | Why it matters |
|---|---|
| Reconciliation runs before any stage that references canonical IDs | Membership composites and Org references all assume canonical IRIs. |
| Resolver stages (8b/c/d) run AFTER reconciliation, BEFORE the critic | Resolver output feeds the critic; running before reconciliation would use raw (non-canonical) Person ids in composites. |
| Strict validation runs BEFORE JSON-LD output assembly | Two layers strip `_`-prefixed fields — validator (`StrictSchemaValidator`) and output builder (`_drop_internal_keys`). Defense in depth. |
| Reconciliation requires evidence to build a Membership from agent output | Phantom-org guard ("Statistics Botswana" class). Resolver stages have their **own** strict ROR acceptance gate and bypass this — they're the only authorised path to evidence-free Memberships. |

### Identity

| Assumption | Why it matters |
|---|---|
| Composite Membership IDs use `__` (double underscore) | `_extract_composite_pair` accepts `_` and `__` for back-compat; new code uses `__`. |
| ROR URL is the canonical Org id when available | Falls back to GitHub handle / Infoscience id / UUID per `idSource`. |
| `_email` carries `<sha256_prefix>@<domain>` | Resolvers match on domain; agents must never stamp raw emails. |
| Repository `@id` is the GitHub `{owner}/{repo}` handle | `urn:pulse:` prefix added only at output. |

### Idempotency

| Assumption | Why it matters |
|---|---|
| Resolver stages are idempotent — re-running adds nothing | Existing Org IRIs + Membership composites pre-computed as de-dup sets. Safe to re-extract a cached graph. |
| DuckDB IRI migrations are atomic | CTAS-swap (`CREATE shadow → INSERT → DROP original → RENAME`) wrapped in `BEGIN/COMMIT`. A mid-migration crash rolls back to the pre-migration state. |

---

## The affiliation strategy

When the resolver stages find a high-confidence ROR match for a Person, they create:

1. **`org:Membership`** linking Person → Organization. No role, no dates (we have no evidence).
2. **`org:Organization`** stub with `pulse:ror`, `schema:identifier`, `identifiers.uuid`, `schema:name`, `idSource = pulse:ror` — only when that ROR URL isn't already in the graph.
3. **Provenance** via `_source` on both entities. Stripped at output unless `include_internal_fields=true`. Values: `resolve_company_to_ror`, `resolve_bio_to_ror`, `resolve_bio_to_ror_llm`.

```mermaid
graph LR
    P[schema:Person] -->|org:hasMembership| M[org:Membership<br/>id=PersonId__RorURL]
    M -->|org:organization| O[org:Organization<br/>id=RorURL<br/>idSource=pulse:ror]
    style P fill:#e7f1ff,stroke:#3a6da3
    style M fill:#e8f5e9,stroke:#3c7c46
    style O fill:#fff5e6,stroke:#b07a2e
```

**Acceptance gate** (shared across stages 8b/c/d):
- Top-1 ROR hit score ≥ 0.55
- Top-1 types ∈ {company, education, funder, facility, government, nonprofit}
- Top-2 score gap ≥ 0.02, OR top-1 name (with country stripped) matches the query exactly

The LLM stage (8d) additionally requires `confidence ≥ 0.7` from the bio-resolver agent and a verbatim quote from the source text in `reason`.

---

## Internal namespaces (for RDF consumers)

The pipeline collects rich metadata the v2 ontology doesn't model — but we still want it available for SPARQL queries when consumers opt in via `?include_internal_fields=true`. Two separate non-ontology vocabularies handle this:

- **`gme-internal:`** → `https://openpulse.science/git-metadata-extractor#` — catch-all for GitHub / ORCID / Infoscience / ROR fields without an ontology term. `_company` → `gme-internal:company`, `_bio` → `gme-internal:bio`, etc.
- **`publiccode:`** → `https://yml.publiccode.tools/` — when a repo carries `publiccode.yml`, scalar/list top-level fields are hoisted into this namespace (`publiccode:license`, `publiccode:softwareType`, …) so they're directly queryable. Nested sub-trees stay inside `gme-internal:publiccode`.

Both namespaces register in `@context` only when `include_internal_fields=true`, so default output stays strictly ontology-conformant.

---

## Observing one run

Set `include_run_report=true` on GET or POST extraction for the actual generation
and post-processing timeline. The optional `run_report` includes stage outcomes,
activity and retrieval links, property-change summaries, validator results and
model usage. Default requests do not take report snapshots or attach the report.
Cache hits are labelled reuse and do not claim fresh extraction or model cost.
See the [API contract and example](v2-api-reference.md#optional-run-report).

The report records function execution and explicit outcomes; stage completion
does not imply every optional side effect, such as a configured store write,
took place. Validation conformance and model/retrieval failures remain separately
inspectable. `stats.stages_completed` is retained for compatibility and is not
the authoritative execution timeline.

## Env flags worth knowing

| Flag | Default | Effect |
|---|---|---|
| `V2_AGENT_RUNTIME_DEFAULT` | `rule_based` | Pipeline mode (`rule_based` / `llm` / `hybrid`). |
| `V2_RESOLVE_COMPANY_TO_ROR` | `true` | `resolve_company_to_ror` (deterministic `_company` → ROR). |
| `V2_RESOLVE_BIO_TO_ROR` | `true` | `resolve_bio_to_ror` (deterministic bio/blog/email → ROR). |
| `V2_RESOLVE_BIO_TO_ROR_LLM` | `true` | `resolve_bio_to_ror_llm` (LLM long-tail). Full LLM runtime only. |
| `V2_RESOLVE_BIO_TO_ROR_LLM_CONCURRENCY` | `4` | Semaphore for the LLM resolver. |
| `V2_HYBRID_REFINER_ENABLED` | `true` | `refine_with_llm` (hybrid runtime). |
| `V2_HYBRID_TIMEOUT_SECONDS` | `60` | Whole refinement deadline (positive, at most 600 seconds). |
| `V2_HYBRID_MAX_ENTITIES` | `12` | Maximum selected existing entities (1?100). |
| `V2_HYBRID_EXTENDED_ENABLED` | `false` | Broader resolver/rescue/discovery/signals passes within the same deadline. |
| `V2_APPLY_CRITIC_PRUNING` | `false` | Whether `llm_critic` actually prunes (vs. soft log). |
| `V2_LINK_VERACITY_ENABLED` | **`true`** | `link_veracity` (Selenium + LLM URL verification). On in LLM mode; set `false` for batch runs. Rule-based mode skips it unconditionally. |
| `V2_CONCEPT_TAGGING_ENABLED` | `false` | `concept_tagging`. Backend via `V2_CONCEPT_TAGGING_BACKEND` ∈ {`epfl_graph`, `wikipedia`, `llm`}. |
| `V2_EXPAND_OWNED_REPOS` | `false` | Materialise each owned repo as a full entity instead of a `pulse:owns` reference. |
| `V2_MAX_CONCURRENT_AGENTS` | `8` | Per-stage fan-out concurrency. |
| `V2_PIPELINE_CACHE_ENABLED` | `true` | Outer `/extract` cache. Set to `false` to force a fresh pipeline run. |
| `V2_CANONICAL_OUTPUT_ENABLED` | `true` | `output` carries the v3 canonical shapes. `false` restores the v2 shape. |
| `V2_SUBSTRATE_ENABLED` | `false` | `substrate_projection` + `substrate_write` (the raw layer in named graphs). |
| `V2_SUBSTRATE_STORE_URL` | unset | Oxigraph root the substrate is written to. Unset: projected and returned, stored nowhere. |
| `V2_SUBSTRATE_VALIDATE` | `true` | Validate each substrate slice against the raw shapes at write. Reports, never refuses. |

Defaults verified against `api/_helpers.py` and `pipeline/orchestrator.py` on 2026-07-29. Full list: [`.env.example`](https://github.com/Imaging-Plaza/git-metadata-extractor/blob/main/.env.example).

---

## Where to go next

| To understand… | Read |
|---|---|
| How the layers fit together | [Architecture Overview](architecture/overview.md) |
| The index-layer split and version pinning | [Cross-Repo Contract](cross-repo-contract.md) |
| Post-agent stage sequencing | `git_metadata_extractor/pipeline/run.py` — ordered chains executed by `services/extraction.py` |
| Agent plans and fan-out | `git_metadata_extractor/pipeline/orchestrator.py` — `PLAN_BY_TYPE` (line ~120) |
| Individual stages | `git_metadata_extractor/pipeline/stages/` — one module per stage; resolvers are `resolve_*.py` |
| Schema source of truth | `git_metadata_extractor/schema/json/` (agent + strict) and `schema/ontology/open-pulse-ontology.ttl` |
| Deterministic field mappings and policies | [Source-to-ontology mappings](architecture/overview.md#source-to-ontology-mappings) |
| Env flags and gates | `git_metadata_extractor/api/_helpers.py` — every `V2_*` reader lives here |

The former "deep reference" pointer (`.internal/v2-pipeline-reference.md`) was
removed: that directory is untracked, so the file does not exist in a fresh
clone. The stage inventory above replaces it.


## Enrichment evidence and incomplete coverage

Rule-based and hybrid repository generation preserve explicitly requested paper
references from `CITATION.cff` (preferred article), `CITATION.bib`, and README
citation sections. `parsers/project_citations.py` prepares these facts from the original fetched
README before HTML cleanup;
`mapping/config/agent/repository.yaml` carries them through the intermediate;
output assembly emits DOI/arXiv IRIs as `schema:citation`. The canonical and raw
shapes permit external citation IRIs. A reference can therefore survive without
inventing the authors or publication date required for a ScholarlyArticle node.
Article enrichment searches explicit DOI/title evidence before repository-name
queries. Incidental bibliography entries and software archive DOIs are not
project-paper evidence.

ROR organization matching requires a complete name, alias, explicit acronym, or
all distinctive words of one candidate name. A lone shared subject word does not
establish identity. Conflicting institutional websites block name-based identity
and parent matches; host comparison includes the domain suffix. Shared hosting
sites provide no website identity evidence. Exact names made entirely of generic
words need an affirmative website match in the organization agent. Authoritative
shared external identifiers remain a separate parent-selection signal.

Resolver-created ROR organizations reuse the identity normalizer, supplying
`schema:identifier` and retaining a server UUID before strict validation. This
repairs late-created stubs without relaxing the schema. Raw/canonical projection
also reads an accepted ROR from `schema:identifier` when a late hybrid resolver
keeps a UUID node ID; existing references keep the same target.

Contributor retrieval returns structured coverage alongside the accounts. GIMIE
results have unknown completeness because the sidecar provides no pagination
metadata. If it provides no usable identities, the provider attempts at most
three GitHub REST pages of 100 linked accounts. Completed REST pagination does
not establish coverage of anonymous authors. Failed or truncated retrieval emits
an incomplete-coverage warning and a partial context-gather outcome in the
optional run report. Partial/unavailable results are not written to the pipeline
cache, so subsequent requests can recover. Upstream limits can still leave a
minimal graph; inspect warnings rather than interpreting missing contributors as
proof that a repository has none.

For GitHub's explicit oversized contributor-history refusal only, up to three
advertised recent-commit pages (300 rows) supply linked authors. A failed page
stops sampling and preserves earlier identities and the error. Coverage remains partial with scope
`recent_commit_authors`; these are neither all authors nor a ranking by total
contributions. Sampled identities have unknown counts unless another lookup
verifies them. Authentication failures, exhausted quota and Retry-After responses
do not trigger this fallback.

Late affiliation producers now register memberships for strict validation and
link them from their Person. Both membership collections reuse the original
accepted body, preserving UUID, role, dates and source evidence. Routing tests
exercise strict validation and assembly before projection: SHACL alone cannot
detect an entity placed in the run metadata graph.

If strict validation excludes a Person, dependent memberships are removed even
when their organization remains. Long email top-level domains and plus addresses
are accepted by the strict Person contract. Hybrid organization writers normalize
GitHub handles to profile URLs before strict validation, preserving existing IDs
and inbound membership references.

The async rule-based Person agent offloads synchronous provider calls to worker
threads. Its configured fan-out can overlap I/O, and the event loop can process
cancellation. An already running thread still relies on its provider timeout;
cancelling the extraction does not forcibly stop that network operation.

Infoscience calls share a process-local request gate and cooldown across worker
threads, with at least one second between HTTP attempt starts. Pacing counts
against the 30-second total queue/request/retry budget. A call has at most three
transient attempts; a longer Retry-After is preserved as a cooldown. Optional
enrichment failures retain base entities and warn. They are not cached as empty
provider results, and their explicit unavailability prevents pipeline caching.
Person searches without an ORCID hint or a qualifying name are skipped because
the matcher cannot accept their results. Organization lookups also run off the
event loop. Separate extractor processes do not share this pacing limit.

The existing reconciliation stage recovers software authors from fetched
DESCRIPTION `Author:` fields only when an explicit `aut` role and checksum-valid
ORCID support the identity. It never evaluates `Authors@R`. Exact, unambiguous
ORCID matches reuse an existing Person; conflicts remain warnings. Names and
identifiers read from the document stay in the GitHub substrate graph, without
claiming an ORCID API lookup. Unsupported identities still produce honest
missing-author warnings rather than fabricated profiles.

Public Infoscience searches deliberately omit `INFOSCIENCE_TOKEN`. The helper
sends it only for an explicit authenticated request; token validity alone does
not establish permission to search. Responses carrying an explicit AWS WAF
CAPTCHA/challenge header produce a diagnostic and cooldown, without attempting
to solve the challenge. An ordinary HTTP 405 remains a distinct permanent error.

See the [original enrichment review](enrichment-fixes-2026-11-13.md) and the
[membership and availability follow-up](availability-fixes-2026-11-16.md) for
measured results and verification limits.
