# Simplification and direct API verification

The current refactor makes deterministic extraction the default and bounds
optional hybrid enrichment. It preserves evidence and reports missing metadata
instead of inventing people or article facts to satisfy validation.

## What changed

- Identifier reconciliation shares exact identity handling before validation
  and projection, preserving conflicts, references and source evidence.
- Ownership inference links observed entities. Fork-parent references create
  repository records without invented Person authors.
- Article, membership and contribution agents share ordered context collection.
  Unused owner, organization-lookup and provider-construction helpers are removed.
- CFF citations distinguish a published DOI from its arXiv mirror and publisher
  PDF link. Legacy HTTP and mixed-case DOI resolver URLs normalize consistently.
- Root `dev/` is entirely Git-ignored. Its 139 formerly tracked files remain
  locally unchanged; maintained documentation no longer depends on them.
- The operations guide describes separate extractor/sources services and the
  current runtime controls, replacing obsolete monolith maintenance instructions.

## Live results

The initial six-repository matrix used `45b982b`, direct ORCID/Infoscience/ROR
APIs, live GitHub, four concurrent Docker trials and two agents per extraction.
There was one trial per runtime/repository, a fresh provider database per trial,
and no pipeline cache. Hybrid used `openai/gpt-oss-120b`, a 60-second enrichment
budget and a maximum of 12 selected entities.

| Repository | Rule-based seconds | Hybrid seconds |
| --- | ---: | ---: |
| ANTsX/ANTs | 175.9 | 181.7 |
| EPFL-LCSB/ETFL | 39.6 | 47.8 |
| napari/napari | 202.6 | 214.6 |
| astropy/astropy | 229.5 | 235.1 |
| cran/lme4 | 18.9 | 21.6 |
| torvalds/linux | 176.2 | 202.4 |

All twelve trials completed before the 600-second deadline. Medians were
176.0 seconds rule-based and 192.0 seconds hybrid. Rule-based made no model
requests; hybrid recorded 34 requests, 117,363 prompt tokens and 5,275 completion
tokens across its six runs. These are observations from one sample, not a
throughput guarantee. November's run used snapshots, so historical differences
cannot be attributed solely to code changes.

Canonical SHACL passed 10/12 outputs. Both CRAN results correctly lacked an
observed Person author, which the ontology still requires. Substrate SHACL
passed 12/12. No duplicate canonical IDs, competing entities sharing the checked
exact identities, or malformed Person ORCID identifiers were found. Structural
validation does not establish factual accuracy.

ETFL retained its primary paper with an ORCID-linked author. ANTs ownership
pointed to its GitHub organization. Linux included 23 linked people and explicitly
reported that they came from a partial recent-commit sample.

The matrix exposed a further Astropy CFF parsing defect. After fixing it, two
separate live follow-up trials retained `10.3847/1538-4357/ac7c74` as a citation:
201.2 seconds rule-based and 205.2 seconds hybrid, with both graph layers passing
SHACL. This is a retained paper link, not a fabricated full Article/Deposit.
Original failed-coverage results remain alongside the follow-up artifacts.

Infoscience supplied records but later returned WAF/cooldown warnings in seven
initial trials. Extraction completion therefore does not imply complete enrichment.
Public searches intentionally omit the bearer token; no challenge was bypassed.

## Verification and reproduction

Final offline Docker verification passed **2,273 tests**, with two skipped and
three explicitly excluded live-provider tests (171.22 seconds). Focused checks covered ownership sequence,
fork-parent authorship, identity collisions, shared HTTP clients and citations.
The clean export without `dev/` passed 13 documentation tests, 10 development
script tests and the strict Pages build. Generated Pydantic models were current;
the independent sources revision still matched its lock.

For another benchmark, use the existing experiment runner described in
[sources benchmark](sources-benchmark.md), with `--source-mode direct`, fresh
output directories and `--include-run-report`. Do not reuse failed trial output
paths. Optional index retrieval was disabled for this matrix.

Local artifacts live in `data/benchmarks/simplification-20261201/`: execution
metadata, per-trial outputs, quality reports, original citation evidence,
historical references and the separate `postfix-astropy/` follow-up. That data
is intentionally untracked. The configured-credential scan found no matches;
all task-owned live containers were removed.
