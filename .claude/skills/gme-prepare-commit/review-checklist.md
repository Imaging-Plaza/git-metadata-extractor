# Commit review checklist

Use this in step 3 of the skill. Each item comes from an `AGENTS.md` rule.
When an item applies, read that section rather than relying on this summary.

## Every commit

- **Scope.** Every hunk serves the task: no drive-by refactors, renames,
  moved public modules or reformatting (*Editing rules*).
- **Stands alone.** Nothing in the commit needs code that exists only in
  unselected files.
- **No secrets or personal data.** No tokens, `.env` contents or bearer
  values in code, tests, fixtures, docs or logs. No names or emails from real
  extractions: generated responses and explainer pages under `data/` are never
  committed (*Configuration*, *Shared Claude Code setup*).
- **Internal fields stay internal.** No `_`-prefixed field reaches an API
  response, JSON-LD, RDF or any external artefact (*Internal pipeline metadata*).
- **Tested and documented.**
  - A behaviour change comes with a test that fails without it.
  - The documentation still describes the code: `docs/`, the AGENTS.md
    pipeline list, the env-var table, the code map.
- **Failures are loud.**
  - A missing required variable fails fast, naming the variable but not its value.
  - An unavailable provider is never cached as an empty result.
  - Snapshot mode never falls back to live APIs.

## By area

| The change touches | Check |
|---|---|
| `schema/json/` | Pydantic models regenerated and committed (`just v2-models-generate`). The agent schema stays a superset of strict. |
| `mapping/config/` | The YAML's version is bumped. No duplicate Python field table. Shared choices sit in the typed policy YAML (*Mapping change rules*). |
| `ontology/patches/`, `vendor/`, `schema/generated/` | The patch is numbered and listed in `ontology/patches/README.md`. Generated files come from `generate_from_ontology.py`, not hand edits. |
| pipeline stages or `pipeline/run.py` | The AGENTS.md stage list is still true. `[LLM]` stages and `link_veracity` stay skipped in `rule_based`. Gated stages honour their flags and defaults. |
| hybrid refiners | New refiners use `run_refiner_prompt` and the input budget. Changed hybrid settings change the cache key. |
| providers and caches | Partial or failed lookups are kept out of the pipeline cache. Dataset and snapshot identities are preserved. Sync I/O in async agents goes through `asyncio.to_thread`. |
| identifiers | Priority stays ORCID → ROR → handle → `urn:pulse:{uuid}`. Composites use `__`. `identifiers.uuid` stays server-generated (*Identifier conventions*). |
| ownership, contributors, articles | No fabricated Person, author, contribution, DOI or date. Unresolved targets are pruned, not invented (*Baseline and bounded hybrid policy*, *Enrichment quality contracts*). |
| `store/`, `unify/`, `/v2/graph/*` | No endpoint accepts SPARQL. IRIs pass through `store.terms.iri_term`. Canonical is validated before `DROP`. The substrate stays append-only. |
| API routes | Every route outside the open set runs `verify_token` (`tests/v2/test_auth.py`). |
| sources boundary | No import of `open_pulse_sources` or index libraries (`tests/v2/test_sources_boundary.py`). Source operations go over HTTP. |
| `config/services/sources.lock.json` | The paired sources commit exists, and is published before CI needs it (`docs/cross-repo-contract.md`). |
| `.claude/` | Attribution stays off. Machine-specific paths and permissions go in `settings.local.json`. |
| `scripts/` | Logic has tests under `tests/`. Anything `tests/dev` imports stays stdlib-only. |
