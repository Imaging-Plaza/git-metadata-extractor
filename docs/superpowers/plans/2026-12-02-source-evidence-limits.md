# Improve source availability and evidence coverage

> **For agentic workers:** Use subagent-driven development for the independent tasks below; verify integration in Docker.

**Goal:** Reduce avoidable Infoscience failures, broaden Linux's bounded contributor sample, and recover explicitly documented software authors without weakening validation.

**Architecture:** Extend the existing HTTP gate, contributor pagination and reconciliation path. Reuse typed models and existing source attribution; add no service, queue or extraction framework.

**Spec:** The user's request to address the three remaining limits. Unknown history, unavailable APIs and unsupported author identities must remain explicit rather than becoming invented evidence.

**Tech stack:** Python/Pydantic, existing REST providers, YAML mappings and RDF validation.

## Constraints

- Implement on `feat/2026-11-refactor`. The user subsequently authorized publication and a PR against `main`. Preserve the prepared ontology and independent sources checkout. Keep all root `dev/` ignored.
- No CAPTCHA solving, token/IP rotation, silent live/snapshot fallback or cached empty failures.
- Do not claim a recent-commit sample is complete history or that ownership proves authorship.
- Author recovery requires explicit software-author evidence and a supported identity; names alone do not justify guessed GitHub profiles.
- Use current Docker test image with networking disabled for regressions. Live checks are bounded and sequential.

## Tasks and ownership

- [x] **Infoscience:** Gate person searches on the same eligibility as result acceptance (ORCID hint or a usable multi-token name). Pace successful HTTP requests under the existing cross-loop lock within the current deadline; preserve cancellation, Retry-After and immediate WAF failure. Offload synchronous org enrichment from its async caller. Cover request count, eligibility, concurrency, deadlines and uncached failures in existing tests. Own provider/Infoscience code, person/org agents and corresponding tests; configuration only if a bounded tuning setting is needed.
- [x] **Linux coverage:** Fetch at most three advertised recent-commit pages, deduplicating validated linked User accounts case-insensitively. Stop on an error, preserve prior evidence, and keep sample counts unknown. Always report partial coverage even at pagination end. Preserve the exact oversized-history trigger and no-retry commit behavior. Own GitHub provider, contributor coverage reporting and relevant tests; no additional provider calls in the test suite.
- [x] **Documented authors:** Conservatively parse folded DESCRIPTION `Author:` entries with explicit `aut` role and valid ORCID, without evaluating `Authors@R`. Top-level CFF software authors may reuse the same identity contract; preferred-paper authors must remain separate. Recover Persons and author references inside existing reconciliation, before identity normalization/validation. Reuse exact identities, preserve document provenance in the GitHub slice, and never assert an ORCID API observation for an identifier read from a file. Own the author parser/helper, reconciliation integration, source routing and focused tests. Retained CRAN DESCRIPTION should recover exactly six authors.
- [x] **Integration:** Review independent diffs; update AGENTS and human docs for the actual behavior. Run full offline suite, schema checks and bounded direct-API probes. Record remaining upstream limits and commit locally.

## Review focus

1. Infoscience deadlines include time waiting for pacing; a cancelled caller releases the lock.
2. Linux pagination follows only a next-page signal, never arbitrary Link URLs, and cannot claim complete coverage or sampled lifetime counts.
3. CRAN contributors/maintainers without `aut` are not promoted to authors; malformed or name-only identities stay unsupported.
4. Document-derived names and ORCIDs retain their observed GitHub document provenance through canonical and raw projection.
5. Existing no-fabrication, identity-conflict and strict snapshot tests remain intact.

## Starting evidence

- Base `b9d6902`; previous offline suite 2273 passed, 2 skipped, 3 live-only tests excluded.
- Infoscience already serializes requests per process, but does not pace successes; four concurrent benchmark processes do not share cooldown.
- Linux currently samples one 100-record commit page after an explicit oversized-history refusal.
- Retained `cran/lme4` DESCRIPTION already names six `aut` people with ORCIDs. The pipeline fetches this file but does not use its author evidence.

## Completed verification (2026-12-02)

- Final offline Docker V2 suite: 2,296 passed, 2 skipped, 3 live-only tests deselected. Command: `pytest tests/v2 -q -k "not real_provider_call" --no-cov --disable-warnings --tb=short --show-capture=no` in `gme-test:20261116-fixes`, current checkout mounted read-only, networking disabled.
- Sources service/retrieval suite: 552 passed, 6 skipped, 16 deselected in Docker. The retained test image needed its declared RDFLib dependency and tokenizer cache installed; tests used temporary writable data storage and no network.
- Paired HTTP/MCP contracts: 3 passed in Docker with both service modules explicitly imported.
- Both generated-model checks, ontology preparation, sources-lock verification, strict Pages build and diff whitespace check passed. Safe checkout tests: 23 passed; Pages assembler: 13 run, 2 skipped.
- Independent review caught replaced ORCID source assertions and false conflicts from duplicate exact identities. Both now have regression coverage and were re-reviewed successfully.
- Live Linux provider-only probe: 23 linked users on page one, 44 after page two, 78 after page three, 2.47 seconds total. Counts remain unknown and coverage partial. No downstream enrichment was included in that timing.
- The retained cran/lme4 DESCRIPTION fixture recovers six authors through actual generation, reconciliation, strict validation and both SHACL projections. No fresh full live hybrid/LLM run is claimed for this follow-up.
- Infoscience pacing cannot guarantee upstream WAF acceptance. Unsupported author identities remain warnings. The independent sources revision in the lock was published before GME; ontology preparation changes remain local to the submodule.
