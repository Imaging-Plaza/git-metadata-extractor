# Git Metadata Extractor

Turn a GitHub repository, user or organization URL into a research graph:
software, people, organizations, affiliations and publications, returned as
JSON-LD in the Open Pulse v3 canonical shapes. The HTTP API is `/v2`. Index
retrieval runs in the separate
[open-pulse-sources](https://github.com/sdsc-ordes/open-pulse-sources) service
over HTTP.

[Get started](getting-started.md){ .md-button .md-button--primary }
[Explore the architecture](architecture/explorer/index.html){ .md-button }
[Browse the ontology](architecture/ontology/index.html){ .md-button }

## Where to go

| Page | For |
|---|---|
| [Getting started](getting-started.md) | Install, run, first request |
| [What GME tells you](what-gme-tells-you.md) | One answer explained in plain words, with every field of the ontology |
| [API reference](v2-api-reference.md) | Endpoints, jobs, authentication, configuration |
| [Migration 3.x to 4.0](migration-v3-to-v4.md) | What changed in the output and the deployment |
| [Architecture overview](architecture/overview.md) | The parts and how they fit, on one page |
| [Interactive explorer](architecture/explorer/index.html) | C4 views from context to code, flows step by step, the data model |
| [Interactive ontology](architecture/ontology/index.html) | Classes and shapes per layer as diagrams, merge rules, enumerations |
| [Extraction pipeline](v2-pipeline.md) | Agent plans, stage order, runtime gates |
| [Sources contract](cross-repo-contract.md) | Pairing with open-pulse-sources |
| [Operations runbook](OPERATIONS_RUNBOOK.md) | Running the service |
| [More](more.md) | Detailed references and project history |

## Runtimes

| `agent_runtime` | Behavior |
|---|---|
| `rule_based` (default) | Deterministic generation and resolution; no LLM |
| `hybrid` | Rule-based generation, then bounded LLM refinement of existing entities |
| `llm` | Per-entity LLM agents and the LLM-only stages |

## Documentation versions

`dev` and `latest` follow `main`. Each release publishes its own version, and
`stable` points to the newest final release.
