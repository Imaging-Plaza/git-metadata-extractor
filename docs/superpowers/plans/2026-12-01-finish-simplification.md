# Finish the local simplification

> **For agentic workers:** Use superpowers:subagent-driven-development to implement and review these bounded tasks.

**Goal:** Finish the current refactor with dependable extraction, fewer competing implementations, clear maintained documentation, and an entirely local-only root `dev/` directory.

**Architecture:** Keep the existing API, provider boundary, YAML mappings and stage sequence. Consolidate repeated input handling into a small function module; remove unreachable implementations. Preserve source evidence rather than synthesize people to satisfy shapes.

**Tech stack:** Python, Pydantic, FastAPI, JSON-LD/SHACL, Docker and Git.

**Spec:** The user's four extraction priorities and latest cleanup goal, concretized below. This extends `2026-12-01-simplify-extraction.md`.

## Scope and constraints

- Continue locally on `feat/2026-11-refactor`; no push or merge to main.
- Preserve public interfaces, exact-match identity rules, provenance and strict snapshot isolation. Direct ORCID/Infoscience APIs are explicitly authorized for the six-repository benchmark.
- Keep the independent sources checkout and modified ontology untouched.
- Ignore `/dev/`, remove its existing tracked entries from the index, and preserve every local file. Keep `scripts/dev/` and `tests/dev/` tracked.
- Retain deliberate typed provider wrappers and agent contracts; do not introduce a framework or redesign ontology to hide validation gaps.
- Run application tests in Docker. Record upstream outages separately from successful extraction.

## Tasks

- [x] **Live verification:** Complete all twelve direct-API trials, inspect canonical/substrate shapes, exact identities, citation retention and bounded model usage. Save a reproducible local report with source-mode and historical-comparison limitations. Remove only task-owned containers.
- [x] **Owner evidence:** In `pipeline/stages/ownership_check.py`, reproduce the remaining inference path that invents a Person for a missing GitHub owner. Retain normalization and observed-owner linkage, preserve fork-parent repository references without inferred authors, remove unsupported person fabrication and the unused `_synthesize_owner_person_stub`. Update affected behavior tests in `test_ownership_check.py` and stale comments in `pipeline/run.py`. Verify the full ownership sequence, not only author fallback.
- [x] **Consolidation:** Share deterministic agent context collection across article, membership and contribution agents without changing ordering, prefix filtering or object references. Remove the unused organization lookup registrar/helper in `reconciliation.py` and unused provider builder in `providers/runtime.py`; retain the active collision-aware lookup and shared HTTP client construction. Run article/membership/contribution, identity/reconciliation and provider-boundary regressions before and after.
- [x] **Local development artifacts and docs:** Update `.gitignore`, README, AGENTS, ontology patch guidance and stale sidecar references. Index-only removal of root `dev/`; verify file hashes remain unchanged. Keep recreated sources-checkout paths valid. Build the site and run documentation/development-script tests from a clean tracked export without root `dev/`.
- [x] **Observed citation regression:** Astropy's CFF contains a published DOI, an arXiv mirror and publisher PDF URL. Trace the parser ambiguity, preserve the explicit preferred paper citation, and reject genuinely ambiguous competing papers. Add failing/passing regression and rerun the two Astropy trials separately.
- [x] **Integration:** Independent review, full offline V2 tests, schema generation check, targeted lint and diff checks. Preserve user-owned changes, record precise limitations, commit only the completed local cleanup.

## Review focus

1. Missing owner evidence must not become a Person or contribution; dangling relationships must be removed through the existing sequence.
2. Context consolidation must preserve existing entity ordering and references.
3. Removing dead helpers must not change organization identity conflict handling or snapshot/direct provider selection.
4. A clean checkout must build documentation without local development artifacts.
5. Local `dev/` contents and the independent sources repository must survive Git index cleanup byte-for-byte.

## Execution record

- Start: `45b982b`; prior offline suite: 2263 passed, 2 skipped, 3 deliberately excluded live-provider tests.
- User-owned ontology changes and local development files are preserved. Existing feature checkout is used as explicitly requested by the repository's operating guide.
- Read-only audits identified the concrete tasks above. Runtime code remained fixed through the twelve-trial live run.


## Completion evidence

- Final Docker suite after the legacy DOI correction: **2273 passed, 2 skipped,
  3 deselected**, 171.22 seconds. Existing validation/library warnings remain.
  Command: `docker run --rm --network none --mount type=bind,source=D:/pro/git-metadata-extractor,target=/app,readonly --tmpfs /app/logs --tmpfs /app/.pytest_cache gme-test:20261116-fixes tests/v2 -q -k "not real_provider_call" --no-cov --disable-warnings --tb=short --show-capture=no`.
- New ownership-sequence regressions failed in three cases before the fix;
  fork-parent authorship regressions also failed before removal of fabricated
  evidence. Final focused owner suite: 56 passed.
- Consolidation: 123 focused tests passed before and after; 18 original/shared
  collector comparisons preserved ordering and object references.
- Citation regressions reproduced Astropy loss and legacy DOI loss before their
  fixes. Final citation/DOI focused suite: 92 passed.
- Twelve initial direct-API trials completed. Separate live Astropy follow-up
  retained its preferred-paper DOI in both modes; both layers passed SHACL.
  See `docs/simplification-results-2026-12-01.md` for the quality limits.
- Clean export excluding root `dev/`: 13 documentation tests, 10 development-script
  tests and `python scripts/docs/build_site.py --output /results/site` passed
  in Docker with networking disabled. The docs tests intentionally exercise
  rejection of a broken link; that expected negative case is not a build failure.
- `scripts/v2/generate_v2_models.py --check`: agent and strict models current.
  `scripts/dev/sources_checkout.py --check`: pinned sources revision verified.
- `git diff --check` and staged diff check passed. Focused Ruff comparisons
  introduced no diagnostics; the pre-existing global lint backlog is outside
  this cleanup, so the repository is not claimed globally lint-clean.
- Independent review identified the legacy DOI regression; the shared-normalizer
  fix passed scoped re-review with no remaining important finding.
- All 139 removed Git index entries still exist locally with identical SHA256
  contents. `git ls-files -- dev/` is empty; `/dev/` is ignored and `scripts/dev/`
  and `tests/dev/` remain tracked. The independent sources repository is unchanged.
- Configured-credential artifact scan: 149 files, zero matching files or read
  errors. Live benchmark containers and network were removed; unrelated services
  were left running. No push, merge to main or vendor/source modification.

## Remaining external and metadata limits

Infoscience WAF/cooldown can leave enrichment incomplete. Linux's recent-commit
contributor sample is explicitly partial. Unknown repository authors remain
missing and can produce canonical shape warnings; citation links need not have
complete supported Article/Deposit metadata. These limits are recorded rather
than masked by invented facts or silently weakened validation.
