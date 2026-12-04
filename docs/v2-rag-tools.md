# V2 RAG Agent Tools

LLM agents call retrieval tools to ground people, organizations, articles and
repositories in indexed records such as ORCID, ROR, Infoscience and OpenAlex.
Each tool is a pydantic-ai `Tool` in
`git_metadata_extractor/agents/llm/agent_tools/*_rag.py` over an HTTP adapter in
`git_metadata_extractor/providers/*_rag.py`. Indexing, embedding, search,
filtering, reranking and record hydration run in
[open-pulse-sources](https://github.com/sdsc-ordes/open-pulse-sources), which
also documents the indices and how to build or refresh them. The extractor
never opens an index.

## Reaching the sources service

| Variable | Meaning |
|---|---|
| `SOURCES_API_URL` | Service root. Unset: no RAG provider is built |
| `SOURCES_API_TOKEN` | Bearer token, required once the URL is set |
| `SOURCES_API_TIMEOUT_SECONDS` | HTTP timeout, default 30, maximum 300 |
| `V2_<PROVIDER>_RAG_ENABLED` | One gate per provider (table below), default `true` |

Each adapter method is one authenticated
`POST /v2/retrieval/{provider}/{method}` (`search`, `fetch_chunks`,
`fetch_records`, `lineage`, `lookup`), or `/v2/snapshots/{provider}/{method}`
when `source_mode=snapshot`. The query, collection or scope, `top_k`, `filters`
and `rerank` arguments are forwarded unchanged; sources applies filter
allowlists, scopes and reranking. The boundary is described in the
[cross-repo contract](cross-repo-contract.md#http-surfaces).

## Tools

| Tools | Source | Gate | Default agents |
|---|---|---|---|
| `search_infoscience_rag`, `fetch_infoscience_chunks`, `fetch_infoscience_records` | Infoscience (EPFL) | `V2_INFOSCIENCE_RAG_ENABLED` | person, organization, article; scout (search) |
| `search_ethz_research_collection_rag`, `fetch_ethz_research_collection_chunks`, `fetch_ethz_research_collection_records` | ETH Research Collection | `V2_ETHZ_RESEARCH_COLLECTION_RAG_ENABLED` | person, organization, article; scout (search) |
| `search_huggingface_rag`, `lineage_huggingface` | Hugging Face Hub | `V2_HUGGINGFACE_RAG_ENABLED` | repository; organization, scout (search) |
| `search_openalex_rag` | OpenAlex | `V2_OPENALEX_RAG_ENABLED` | organization, article, scout |
| `search_zenodo_rag`, `fetch_zenodo_records` | Zenodo | `V2_ZENODO_RAG_ENABLED` | article; scout (search) |
| `search_oamonitor_rag`, `fetch_oamonitor_records` | Open Access Monitor CH | `V2_OAMONITOR_RAG_ENABLED` | article; scout (search) |
| `search_orcid_rag` | ORCID | `V2_ORCID_RAG_ENABLED` | person, scout |
| `search_ror_rag` | ROR | `V2_ROR_RAG_ENABLED` | organization, scout |
| `search_snsf_rag` | SNSF grants | `V2_SNSF_RAG_ENABLED` | person, organization, scout |
| `search_swissubase_rag` | SWISSUbase | `V2_SWISSUBASE_RAG_ENABLED` | article |
| `search_renkulab_rag` | RenkuLab | `V2_RENKULAB_RAG_ENABLED` | repository, person, organization, article, scout |
| `search_github_rag` | GitHub repository index | `V2_GITHUB_RAG_ENABLED` | repository |
| `search_epfl_graph_disciplines` | EPFL Graph disciplines | `V2_EPFL_GRAPH_RAG_ENABLED` | repository, person, organization, article, scout |
| `search_federated_rag`, `lookup_entity_federated` | Several indices at once, fanned out by sources | `V2_FEDERATED_RAG_ENABLED` | repository, organization |

- **Agents** are the per-entity LLM agents of `agent_runtime=llm`; *scout* is
  the context summary in scout mode (`V2_CONTEXT_SUMMARY_SCOUT_MODE=true`).
  Membership and contribution agents get no RAG tools, but `query_orcid`
  (person and membership agents) searches the ORCID index first and falls back
  to the live ORCID API.
- **Defaults** live in `git_metadata_extractor/agents/llm/tool_defaults.py`;
  benchmark profiles can select other toolsets per role. Every role also gets
  `list_sources` and `search_sources`, generic tools over the sources manifest
  and index search.
- **Search and fetch.** Per-index search tools return thin hits (identifiers,
  title, short snippet) and accept `filters` and an opt-in `rerank`. The
  `fetch_*` tools hydrate full records; Infoscience and ETH Research
  Collection bodies come from `fetch_*_chunks(article_uuid)`.
- **Outside the toolsets**, the ROR resolver stages (`resolve_company_to_ror`,
  `resolve_bio_to_ror`, `resolve_placeholder_orgs_to_ror`) use the ROR adapter
  and `rule_based_disciplines` uses the EPFL Graph adapter, so their gates
  matter in every runtime. The hybrid `refine_with_llm` stage also queries the
  ROR, federated and EPFL Graph adapters directly.
- **Telemetry.** Each tool call is recorded in the per-request query log under
  `V2_QUERY_LOG_DIR` (default `logs/v2_queries/`), with service names such as
  `ror.rag.search.<scope>` or `federated.rag.lookup`.

## Scholar snapshots

With `source_mode=snapshot`, every agent role also receives four catalog tools
backed by the sources `/v2/scholar-snapshots/*` API. GME never imports Rete,
opens a snapshot file or accepts a dataset URL from the model.

| Tool | Purpose and bounds |
|---|---|
| `list_scholar_snapshots` | Catalog summaries, optionally by dataset; 20 per page by default, at most 200 |
| `inspect_scholar_snapshot` | One catalog entry and its data card; schema inspection may be unsupported |
| `search_scholar_snapshot` | `prefix` or `contains` term search in one entry; at most 100 results |
| `query_scholar_snapshot` | Read-only SPARQL `SELECT` on one entry; at most 100 rows, limits enforced by sources |

The hybrid person, organization and repository refiners and the organization
resolver receive them too; the membership refiner has no retrieval tools.
Direct mode registers none, and the client rejects snapshot calls there.
Listing or inspecting is not evidence: only a successful search or query
records the snapshot as used, and values are cited through
`list_source_evidence` and `cite_source`. Provenance details are in
[Direct sources and snapshots](snapshot-sources.md#scholarly-catalog-tools-and-provenance).

## Failure behaviour

- **No `SOURCES_API_URL`**: no RAG provider is built and default tools that
  need one are left out (a profile that explicitly requires such a tool fails).
  The ROR resolver stages skip, and `rule_based_disciplines` adds a warning.
  There is no in-process fallback; snapshot mode refuses to run without it.
- **An empty EPFL Graph index**: `rule_based_disciplines` finds no category
  and every repository gets no discipline, without an error. Fill the index
  in sources (`ingest`, or `ingest-rete` outside the EPFL network, then
  `enrich-wikidata`, `enrich-wikipedia` and `embed`); see
  [the sources guide](https://github.com/sdsc-ordes/open-pulse-sources/blob/main/docs/epfl-graph-disciplines.md).
- **Invalid configuration** (a URL with credentials, query or fragment, a URL
  without `SOURCES_API_TOKEN`, a timeout outside 0–300 s) raises when the
  providers are built.
- **A failed call** (network error, HTTP 401/403, 404, 429 or 5xx, or a
  response that violates the contract) logs a warning and returns an empty
  result: `[]` for search and fetch, an empty lineage envelope, and federated
  results with an `errors` entry. Upstream response bodies are not passed on;
  the agent continues.
- **In snapshot mode** the same failure also records a source gap: it appears
  in the response `warnings` and the run is not written to the pipeline cache.
  Snapshot mode never falls back to live APIs.

## Tests

`tests/v2/test_remote_retrieval_tools.py` (tool names, arguments and hits
across the HTTP boundary), `tests/v2/test_remote_retrieval_boundary.py`
(adapter contract, unconfigured runtime, version metadata),
`tests/v2/test_rag_provider_contract.py` (provider signatures) and
`tests/v2/test_tool_catalog.py` (default toolsets). They use fake transports
and never reach sources.
