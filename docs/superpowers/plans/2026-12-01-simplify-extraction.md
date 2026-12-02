# Dependable extraction implementation plan

**Goal:** Fix the retained benchmark defects and simplify the existing pipeline.

**Design:** Keep the current HTTP sources boundary, YAML mappings and graph shapes.
Normalize identifiers before validation, reconcile authoritative identities without
losing references, and materialize explicit scholarly citations only when their
metadata supports a valid article. Deterministic extraction is the default;
hybrid enrichment remains opt-in, targeted and bounded. Consolidate existing
operations rather than introduce another framework.

**Alternatives:** A rewrite would discard useful validation and provenance work;
adding repair stages would compound ordering problems. Repairing the existing
boundaries is the smallest approach compatible with the user's four priorities.

**Constraints:** Work locally on `feat/2026-11-refactor`, preserving user files
and the ontology checkout. No push, new runtime framework, invented citation
metadata, or snapshot fallback to live scholarly services. Run tests in Docker.

## Tasks

- [x] Reproduce and fix malformed Person identifiers and duplicate authoritative
  identities in reconciliation. Preserve membership/contribution links, UUIDs
  and source evidence. Test conflicts and late enrichment as well as early input.
- [x] Reproduce and fix missing explicit citation articles in the existing
  citation parser/article agent. Preserve citation links when metadata is
  insufficient; distinguish software citations from papers and handle provider
  unavailability without discarding document evidence.
- [x] Verify deterministic defaults and LLM-free execution. Bound optional
  hybrid work using existing runtime/refiner controls; retain base graphs and
  report timeouts. Consolidate overlapping normalization/reconciliation calls.
- [x] Run focused regressions, full offline suite and relevant schema checks in
  Docker; review the combined diff and update operating documentation.

## Verification focus

Malformed versus conflicting identifiers; aliases with membership inverses;
software DOI versus scholarly DOI; unavailable providers in strict snapshot
mode; enrichment cancellation retaining deterministic results.

## Execution record

- Initial HEAD: `4ad6ad8`; branch is not main. User-owned changes:
  modified ontology submodule, `dev/scholar-links/`, and
  `dev/git-metadata-extractor-main-101126.html`.
- Continue in the existing refactor checkout as instructed by AGENTS.md and the
  user, with disjoint file ownership for parallel work.


## Completion evidence

- Docker regression cases were observed failing before their fixes. Final command:
  `docker run --rm --network none --mount type=bind,source=D:/pro/git-metadata-extractor,target=/app,readonly --tmpfs /app/logs --tmpfs /app/.pytest_cache gme-test:20261116-fixes tests/v2 -q -k "not real_provider_call" --no-cov --disable-warnings --tb=short --show-capture=no`.
  Result: **2263 passed, 2 skipped, 3 deselected**, 170.81 seconds.
- The first unrestricted baseline invocation passed 2218 tests; the three
  live-provider tests failed because networking was deliberately disabled.
  Those opt-in calls are excluded from the final offline suite, not counted as
  passing. Existing rdflib/validation deprecation warnings remain (815 warnings
  in the final run).
- `scripts/v2/generate_v2_models.py --check` in Docker: strict and agent models
  up to date. The host `.venv` was hidden with a temporary mount so the checker
  uses the image's Linux generator.
- Ruff baseline/current comparison with identical file permissions:
  **1355 -> 1349 findings**; no added finding categories/functions. The existing
  lint backlog remains; this is not a claim that the repository is lint-clean.
- Independent review identified and reproduced two additional bugs: auxiliary
  hybrid failures counted as complete, and incomplete provider hits suppressing
  valid document articles. Both now have failing-before/passing-after tests;
  reviewer rerun passed 41 tests with no outstanding important findings.
- Shared entity refinement replaces four duplicate handlers. Author fallback
  no longer fabricates people or contribution counts. Identity merging and
  remapping share helpers before validation and final output.
- Local ignored `.env` explicitly selected `llm`; changed only
  `V2_AGENT_RUNTIME_DEFAULT=rule_based` to match the approved baseline.
- Sources checkout and ontology remain untouched. No live 100-repository rerun,
  speedup claim, merge, push or deployment. Temporary test containers use `--rm`.

## Intentional limits

Missing repository authors remain empty and generate canonical SHACL warnings
because that ontology still requires a Person author. No vendor shape was
weakened. Citation links remain when full dates, observed authors or supported
deposits are absent; the benchmark's arXiv citations are not silently assigned
an unsupported ontology platform. Existing provider year-only date normalization
is unchanged. These are explicit remaining metadata/ontology limits, not solved
by adding model calls or inventing facts.
