# Architecture Overview

Start with the [visual field guide](../guide/index.html) for C4 diagrams and
animated sequences, or the [maintenance guide](maintenance.md) for mapping and
ontology changes. The [architecture explorer](explorer/index.html) is an
interactive C4 map that opens from the system down to functions with file
links. It steps through five flows (extract job, pipeline cache hit, hybrid
refinement, substrate and unification, debugging a new ontology version) and
shows the shapes, payloads, cache table and named graphs each step reads or writes.

The explorer is generated. Its source is `explorer/model.js`, built from
[`explorer/project-brief.md`](explorer/project-brief.md) with the
[c4-model-agentic-plugin](https://github.com/caviri/c4-model-agentic-plugin).
`python scripts/docs/architecture_explorer.py status` shows what drifted since
the last build. That covers model lines that moved or changed (recorded in
`explorer/anchors.json`), files changed since the model was committed, and the
docs that name them. `relink --write` fixes moved line numbers. `build`
rewrites the page, `architecture.ttl` and `architecture.jsonld`. `verify`
checks the model, the RDF round trip and SHACL conformance. The
`gme-update-architecture` Claude Code skill runs that workflow.

How the service is put together: the layers, what each owns, and the seams
where things go wrong. For the stage-by-stage tour see
[V2 Extract Pipeline](../v2-pipeline.md); for the index-layer split see
[Cross-Repo Contract](../cross-repo-contract.md).

---

## Two services with an HTTP boundary

The extractor owns ontology graph construction. Sources owns index retrieval,
embedding and storage; the extractor does not install the sources library.

```mermaid
flowchart LR
    CLIENT([client]) -->|"GET/POST /v2/extract"| API
    subgraph GME["gme-api"]
        API[FastAPI app] --> PIPE[pipeline and agents] --> PROV[HTTP providers]
        API --> CACHE[(Extraction cache)]
    end
    subgraph SOURCES["gme-sources"]
        RET["/v2/retrieval + /v2/extractor"] --> STORE[(DuckDB)]
        RET --> QDRANT[(Qdrant)]
        MGMT["/v2/indices management"] --> STORE
        MGMT --> QDRANT
    end
    PROV -->|authenticated HTTP| RET
    API -->|HTTP| GIMIE[GIMIE sidecar]
    PIPE -->|optional| SEL[Selenium]
```

Only sources mounts the index volume. The extractor keeps a separate cache
volume and submits optional indexing jobs over HTTP. Sources runs one writer
worker; this separation does not make DuckDB multi-process writes safe.
Missing sources yields explicit unavailable retrieval, never a local fallback.


---

## Layers

```
git_metadata_extractor/
  app.py              FastAPI app: mounts the /v2 router and /docs UI
  api/                the HTTP surface (URL prefix /v2 — the public contract)
    _router.py        the single APIRouter
    _helpers.py       env gates, stage constants, app-state resolution
    extract.py        GET/POST /extract, _run_extract_job, HTTP/job adapters
    auto_ingest.py    source indexing job submission (opt-in, off by default)
    jobs.py           /jobs/{id}, cancel, /crawl
    system.py         /cache/clear, /health
  jobs.py             async job store backing POST /v2/extract
  config.py           config knobs
  dependencies.py     provider wiring, cache resolver
  log_context.py      request-id logging context
  observation/        per-request external-query log

  pipeline/
    orchestrator.py   agent plans (PLAN_BY_TYPE), fan-out concurrency, retries
    run.py            ordered post-agent stage chains
    stages/           one module per stage

  services/extraction.py  extraction lifecycle, cache lookup, stage-chain execution
  mapping/            typed YAML loader, field engine, target/policy checks
    config/           per-source/entity mappings + shared policies (packaged)

  agents/
    models.py         AgentResult, ProviderSet, TypedEntityBuckets
    registry.py       runtime -> runner table
    llm/<kind>/       per-entity LLM agents (one Pydantic AI run each)
    llm/agent_tools/  tool factories (selenium, ROR, ORCID, *_rag.py per index)
    rule_based/       deterministic counterparts, no LLM
    llm/refiners/     typed hybrid refiners and affiliation/rescue agents

  providers/          the READ layer: GitHub, ROR, ORCID, Infoscience, gimie,
                      *_rag.py HTTP adapters to sources, cache.py (SQLite/WAL)
  schema/             JSON Schemas (agent + strict), JSON-LD context, models
  validation/         strict-schema + SHACL validators
  canonicalization/   ID resolution, string normalisation
  experimental/       NOT production — the pi terminal-agent PoC
```

Two conventions that are easy to trip over:

- **`api/` is a package, not a module.** It was a single 2,500-line `api.py`
  until `3.0.0`. Docs or notes referring to `src/v2/api.py` predate the split.
- **`experimental/` is quarantined on purpose.** Nothing in it is wired into
  the request path; treat it as a sketchpad.

---

## Source-to-ontology mappings

The deterministic path is **source records → prepared facts → agent payloads →
reconciled intermediate graph → raw/canonical projections**. Providers and
adapters fetch records, normalize identifiers/dates and match people or
organizations. YAML maps those facts into ontology fields; Python still builds
relationships and runs reconciliation, inference and graph validation.

Mappings are split by source and entity under
`git_metadata_extractor/mapping/config/`: `github/`, `orcid/`, `ror/` and
`infoscience/` enrich source fields; `agent/` builds the six rule-based entity
payloads; `raw/` and `canonical/` define projection fields. This keeps a source's
meaning and a target's shape local instead of combining every source into one
large mapping. Raw and canonical projections consume the same intermediate;
raw projection runs first so canonical projection cannot discard source facts.

Three shared policy files hold ontology routing/source attribution, extraction
classification, and unifier identity/merge choices. The unifier consumes the
stored raw graphs to build a canonical graph; its graph algorithms remain Python.
YAML does not replace LLM prompts or change pipeline stage order.

Pydantic validates mapping and policy configuration. Target names are checked
against generated models: agent models come from the agent JSON Schemas;
raw/canonical models come from the pinned ontology. Runtime strict JSON Schema
and SHACL validation still check actual outputs. A valid field name alone does
not prove that a source value has the right meaning.

Use the [mapping editing guide](https://github.com/Imaging-Plaza/git-metadata-extractor/blob/main/git_metadata_extractor/mapping/config/README.txt)
as the detailed reference for syntax, policy ownership, validation and adding a
source. Inspect the current inventory without maintaining a second field list:

```bash
python -m git_metadata_extractor.mapping
python -m git_metadata_extractor.mapping --check
python -m git_metadata_extractor.mapping --schema
```

Mapping/policy content, generated target contracts and mapping code contribute
to a fingerprint used by pipeline and agent verdict caches. Restart after edits:
configurations and fingerprints are cached for the process lifetime. Mapping
activities record the fingerprint and contract/version information in the
separate evidence graph, not on canonical entities. This identifies the mapping
used; it does not archive source responses or prove a field's source attribution.

---

## Request lifecycle

```mermaid
sequenceDiagram
    participant C as Client
    participant A as api/extract.py
    participant O as Orchestrator
    participant AG as Agents
    participant P as Providers

    C->>A: POST /v2/extract (Bearer token)
    A->>A: verify_token · classify_url · pipeline-cache lookup
    A->>O: execute(plan for detected type)
    O->>P: context_gather (GitHub, gimie, ORCID…)
    O->>AG: root agent, then fan-out (bounded concurrency)
    AG->>P: provider + RAG tool calls
    O-->>A: TypedEntityBuckets
    A->>A: reconcile · resolvers · validate · infer · build JSON-LD
    A-->>C: job_id, then GET /v2/jobs/{id} -> result
```

`POST /v2/extract` is asynchronous: it returns `{job_id, status, status_url}`
and you poll `GET /v2/jobs/{job_id}`. `GET /v2/extract/{path}` is the
synchronous single-repo variant. Both are behind
`Authorization: Bearer <API_TOKEN>`, which **fails closed** — a missing
`API_TOKEN` yields 503 with no dev bypass. `/`, `/docs`, and `/v2/health`
stay open.

---

## The three runtimes

`agent_runtime` selects agent implementations; the post-agent sequence is the
same in all three.

| Runtime | Generators | LLM stages | Use it for |
|---|---|---|---|
| `rule_based` | deterministic agents | **none** — guaranteed LLM-free, `link_veracity` always skipped | reproducible runs, tests, batch |
| `llm` | LLM agents (one Pydantic AI run per entity) | `context_summary`, `llm_dedup`, `llm_critic` (gated), `link_veracity`, `org_relationships`, `resolve_bio_to_ror_llm` | best coverage |
| `hybrid` | rule-based generators **+** `refine_with_llm` | refiners plus enabled bio-affiliation and GitHub-parent LLM resolution; dedup/critic/veracity/org-relationships are skipped | targeted enrichment of deterministic output |

Hybrid refinement uses typed patch contracts and acceptance checks for people,
organizations, repositories and memberships. The accepted fields and rescue/link
logic live in `pipeline/stages/refine_with_llm.py`; the old three-field summary
does not describe the expanded implementation. Runtime flags and selected
components determine which optional work actually runs.

Request `include_run_report=true` for an observed execution report across both
the generation plan and post-processing stages. It records actual outcomes,
activity/retrieval links, field-change summaries, validation and usage; cache reuse
is explicitly separate from fresh work. See the [API contract](../v2-api-reference.md#optional-run-report).

---

## Hallucination guards

The LLM is never trusted with identity or counts. These run post-LLM, in code:

| Guard | Effect |
|---|---|
| `force_server_uuid` | overwrites the model's UUID with a server-generated one, in `identifiers.uuid` only |
| Repository agent | stars/forks come from GitHub REST, not the model; discipline stays empty when there is no supported domain signal |
| Contribution agent | `schema:author` and `pulse:contributionTo` are stamped from the orchestrator's authoritative pair, whatever the model emitted |
| Article agent | drops the entity when `schema:identifier` is a placeholder DOI (`10.0000/…`) or a sentinel (`UNKNOWN`, `N/A`, `TBD`) with no Infoscience id |
| Membership agents | swap `time:hasBeginning` / `hasEnd` when ORCID returns them inverted |

Related: the orchestrator filters fan-out work items whose GitHub handle
resolves to the wrong account type (an Organization queued as a person, or
vice versa), and materialises a User-account repo owner as a Person when it is
missing from `contributors` — otherwise the owner leaks as a bare-string
reference with no backing entity.

---

## Caches

Three logical caches share one SQLite file (`V2_PROVIDER_CACHE_PATH`,
default `.cache/v2/providers.db`, WAL mode):

1. **Provider cache** — gimie payloads, GitHub REST, ROR / ORCID / Infoscience
   hits. Content-addressed and deterministic.
2. **Agent verdict cache** — LLM results keyed on agent name + identity, so a
   repeat run skips the model call.
3. **Pipeline cache** — the whole `/v2/extract` response for a source URL.

Use a **different path per run profile** (LLM vs rule-based) so the two stay
independently invalidatable. TTL is `V2_PROVIDER_CACHE_TTL_DAYS` (30).

---

## Internal fields

Any key starting with `_` (`_person_ref`, `_company`, `_concepts`, …) is
internal pipeline metadata. It is stripped before strict validation, JSON-LD
output, RDF serialisation, and every external artefact — by two independent
layers, deliberately. Opt in with `?include_internal_fields=true`, which also
registers the `gme-internal:` and `publiccode:` namespaces in the `@context`;
default output stays strictly ontology-conformant.

---

## Identifier conventions

| Entity | `@id` |
|---|---|
| Person | `https://orcid.org/{orcid}` → `https://github.com/{login}` → `urn:pulse:{uuid}` |
| Organization | `https://ror.org/{id}` → `https://github.com/{handle}` → `urn:pulse:{uuid}` |
| Repository | `https://github.com/{owner}/{name}` |
| Article | `https://doi.org/{doi}` |
| Membership | `{person_id}__{org_id}` composite |
| Contribution | `{person_id}__{repo_id}` composite |

Arrows mean "first non-null wins". `identifiers.uuid` is always
server-generated; the LLM never controls it.
