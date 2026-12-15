window.MODEL = {
  project: {
    name: 'Git Metadata Extractor',
    subtitle: 'Imaging-Plaza/git-metadata-extractor',
    title: 'Architecture explorer',
    id: 'gme-architecture',
    intro: 'GME turns a GitHub repository, user or organization URL into an Open Pulse Ontology v3 graph. Start at gme-api: open it to see the job API, the agent orchestrator and the post-agent stage chains. The Dynamic tab steps through five flows; the Data tab shows the shapes, payloads, cache table and named graphs they read and write.'
  },
  source: { repoUrl: 'https://github.com/Imaging-Plaza/git-metadata-extractor', branch: 'main' },
  variants: { label: 'Runtime', items: [
    { id: 'hybrid', name: 'hybrid', tone: 'gold' },
    { id: 'llm', name: 'llm', tone: 'violet' }
  ] },
  view: { startLevel: 2 },
  legend: { dashed: 'optional, gated by a flag, or dev-time' },

  nodes: [
    // ── Level 1: people, the system, externals ──────────────────────────────
    { id: 'client', type: 'person', name: 'API client', icon: 'user', sub: 'portals · scripts · batch runs',
      desc: 'Portals such as Imaging Plaza and Open Pulse, and batch scripts. They submit extractions, poll jobs and read the accumulated graph store over /v2 with a bearer token.',
      path: 'README.md' },
    { id: 'developer', type: 'person', name: 'GME developer', icon: 'user', sub: 'stack · unifier · ontology',
      desc: 'Runs the stack, the unifier and the ontology toolchain through just recipes and scripts; debugs conformance when the pinned ontology moves.',
      path: 'justfile' },
    { id: 'gme', type: 'system', name: 'Git Metadata Extractor', sub: 'GitHub URL → Open Pulse v3 graph', path: '',
      desc: 'Extracts repositories, people, organizations, memberships, contributions and articles from a GitHub URL into JSON-LD in the Open Pulse Ontology v3 canonical shapes; optionally accumulates per-source raw graphs and unifies them.',
      notes: ['The v1 API was removed in 3.0.0; all work targets /v2.', 'experimental/ (terminal-agent PoC) is not wired into the request path and is left out here.'] },
    { id: 'github', type: 'ext', name: 'GitHub API', icon: 'si:github', sub: 'REST · GraphQL', url: 'https://docs.github.com/en/rest',
      desc: 'Repositories, users, organizations and contributors. Called by gme-api providers, by the GIMIE sidecar and by the sources GitHub indices.',
      notes: ['Tokens: GME_GITHUB_TOKEN or a comma-separated GME_GITHUB_TOKEN_POOL (round-robin).'] },
    { id: 'registries', type: 'ext', name: 'Scholarly registries', icon: 'tabler:id-badge-2', sub: 'ROR · ORCID · Infoscience',
      url: 'https://ror.readme.io/docs/rest-api',
      desc: 'ROR (api.ror.org/v2), ORCID (pub.orcid.org/v3.0, OAuth client credentials) and EPFL Infoscience (infoscience.epfl.ch/server/api). gme-api calls them directly in direct source mode; sources harvests them into indices.',
      notes: ['Public Infoscience searches omit the bearer token; AWS WAF challenges fail with a diagnostic and a cooldown, never bypassed.'] },
    { id: 'research', type: 'ext', name: 'Research data sources', icon: 'tabler:books', sub: 'OpenAlex · Zenodo · HF · …',
      desc: 'OpenAlex, Zenodo, Hugging Face, RenkuLab, SNSF, SWISSUbase, ETH Research Collection, OA Monitor, EPFL Graph (graphai), Docker Hub, GitLab, plus the remote .rete snapshot hosts (data.graphplaza.com, huggingface.co). Mostly reached through sources.',
      notes: ['gme-api itself calls OpenAlex only for the extended hybrid discovery DOI lookup.'] },
    { id: 'rcp', type: 'ext', name: 'EPFL RCP inference', icon: 'tabler:brain', sub: 'LLM chat · embed · rerank', url: 'https://inference-rcp.epfl.ch/v1',
      desc: 'OpenAI-compatible endpoint. gme-api LLM agents and refiners use it for chat completions (default openai/gpt-oss-120b); sources uses it for Qwen3 embeddings and reranking.',
      notes: ['Credential RCP_TOKEN. OPENAI_API_KEY / OPENROUTER_API_KEY entries exist but are commented out in model_config.py.'] },
    { id: 'web', type: 'ext', name: 'Public web', icon: 'world-www', sub: 'pages · search · registries',
      desc: 'Arbitrary pages loaded through Selenium (link veracity), DuckDuckGo search, package registries (npm, PyPI, crates.io, RubyGems, Go proxy, Maven) and Wikipedia (concept-tagging backend).' },
    { id: 'ontology-upstream', type: 'ext', name: 'Open Pulse Ontology', icon: 'si:github', sub: 'upstream TTL repository',
      url: 'https://github.com/sdsc-ordes/open-pulse-ontology',
      desc: 'Upstream repository of the ontology (definitions, enumerations, raw/canonical/provenance SHACL shapes). Consumed as a published release: config/ontology.lock.json names the version and the SHA-256 of each file read from it.' },

    // ── Level 2: containers and stores ──────────────────────────────────────
    { id: 'api', parent: 'gme', type: 'container', kind: 'highlight', name: 'gme-api', icon: 'si:fastapi', tag: 'CONTAINER · FASTAPI',
      sub: '/v2 API · agents · stage chains', tech: ['Python', 'FastAPI', 'uvicorn', 'pydantic-ai', 'rdflib', 'pyshacl'],
      path: 'tools/deploy/docker-compose.yml', line: 26,
      desc: 'The extraction service: /v2 routes and async jobs, the per-type agent plan, the post-agent stage chains, the canonical and raw projections, the SHACL gate and the /v2/graph read endpoints.',
      notes: ['Port 1234; package git_metadata_extractor/.', 'API_TOKEN fails closed: unset gives 503, no dev bypass.', 'V2_AGENT_RUNTIME_DEFAULT = rule_based; V2_USE_MOCK_PROVIDERS defaults to true in code.'] },
    { id: 'cache', parent: 'gme', type: 'store', name: 'Provider cache', icon: 'si:sqlite', tag: 'DATA STORE · SQLITE',
      sub: 'one responses table · WAL', tech: ['SQLite', 'WAL'], path: 'git_metadata_extractor/providers/cache.py', line: 45,
      desc: 'One SQLite file (V2_PROVIDER_CACHE_PATH, default .cache/v2/providers.db) holding namespaced rows: provider responses, LLM verdicts, whole /v2/extract responses (pipeline cache) and async job records.',
      notes: ['TTL V2_PROVIDER_CACHE_TTL_DAYS = 30.', 'Use a different path per run profile (rule-based vs LLM).', 'POST /v2/cache/clear deletes every row, jobs included.'] },
    { id: 'gimie', parent: 'gme', type: 'container', name: 'gme-gimie-api', icon: 'si:fastapi', tag: 'CONTAINER · FASTAPI · GIMIE',
      sub: 'repository metadata as Turtle', tech: ['Python', 'FastAPI', 'gimie 0.7.2'], path: 'tools/gimie-api/main.py', line: 70,
      desc: 'Sidecar wrapping the gimie library: GET /gimie/ttl/{path} returns a repository description as Turtle, which gme-api converts to JSON-LD.',
      notes: ['Errors come back as HTTP 200 with the exception text in output.', 'Without GIMIE_API_URL, gme-api runs gimie in-process.'] },
    { id: 'sources', parent: 'gme', type: 'container', name: 'gme-sources', icon: 'si:fastapi', tag: 'CONTAINER · FASTAPI',
      sub: 'retrieval · indices · snapshots', tech: ['Python', 'FastAPI', 'open-pulse-sources 0.4.0'],
      url: 'https://github.com/sdsc-ordes/open-pulse-sources/blob/57dc161db63e82dd9f26017fc846e9001a741eff/open_pulse_sources/service/app.py#L56',
      desc: 'The open-pulse-sources service, an independent repository deployed in the same stack. Sole owner of index configuration, ingestion, embedding and storage; gme-api reaches it only over authenticated HTTP.',
      notes: ['Port 8080, one worker (single index writer).', 'Tested revision pinned in config/services/sources.lock.json.', 'Missing or unreachable sources never falls back to an in-process index.'] },
    { id: 'indices', parent: 'gme', type: 'store', name: 'Source indices', icon: 'si:qdrant', tag: 'DATA STORE · QDRANT · DUCKDB',
      sub: 'vectors · records · .rete', tech: ['Qdrant', 'DuckDB', 'Rete'], path: 'tools/deploy/docker-compose.yml', line: 113,
      desc: 'Qdrant collections (gme-qdrant) and per-index DuckDB files under the gme-data volume, plus optional local .rete snapshot files bind-mounted read-only. Written only by sources.' },
    { id: 'oxigraph', parent: 'gme', type: 'store', name: 'gme-oxigraph', icon: 'database', tag: 'DATA STORE · OXIGRAPH',
      sub: 'named graphs · SPARQL', tech: ['Oxigraph 0.4.11', 'SPARQL 1.1', 'RDF-star'], dashed: true,
      path: 'tools/deploy/docker-compose.yml', line: 122,
      desc: 'RDF store for the substrate (one named graph per platform per run), urn:pulse:graph:canonical and urn:pulse:graph:prov. Written only when V2_SUBSTRATE_ENABLED and V2_SUBSTRATE_STORE_URL are set.',
      notes: ['No authentication and /store is writable, so the port is deliberately not published.', 'POST /store without ?graph= dispatches each quad to its own graph; adding ?graph= would collapse the layer.'] },
    { id: 'selenium', parent: 'gme', type: 'container', name: 'gme-selenium', icon: 'si:selenium', tag: 'CONTAINER · SELENIUM',
      sub: 'remote Firefox browser', tech: ['Selenium standalone-firefox'], dashed: true,
      path: 'tools/deploy/docker-compose.yml', line: 142,
      desc: 'Remote WebDriver used by link veracity and the selenium_fetch tool (LLM runtime), by ORCID activity scraping in providers/github_accounts, and by the sources SWISSUbase and dependents scrapers.' },
    { id: 'unify-cli', parent: 'gme', type: 'container', name: 'Unifier CLI', icon: 'terminal', tag: 'CONTAINER · CLI · PYTHON',
      sub: 'substrate → canonical + prov', tech: ['Python', 'SPARQL'], path: 'scripts/v2/unify.py', line: 150,
      desc: 'One-shot job: reads every substrate graph from Oxigraph, clusters records describing the same entity, merges them by policy, validates, and replaces urn:pulse:graph:canonical; records contested choices in urn:pulse:graph:prov.',
      notes: ['--dry-run reports without writing; --no-enforce publishes a failing graph; --no-provenance skips graph:prov.', 'Exit 1 store unreachable, 2 stale references, 3 canonical refused.'] },
    { id: 'toolchain', parent: 'gme', type: 'container', name: 'Ontology toolchain', icon: 'terminal', tag: 'CONTAINER · CLI · JUST',
      sub: 'prepare · generate · check', tech: ['just', 'Python', 'pytest', 'ruff'], path: 'justfile', line: 254,
      desc: 'Developer commands that move the pinned ontology and prove the code still agrees with it: fetch and patch the release, regenerate models and @context, check mappings, run tests, measure conformance, explain the ontology.' },
    { id: 'ontology', parent: 'gme', type: 'store', name: 'Pinned ontology', icon: 'tabler:file-code', tag: 'FILES · TURTLE · SHACL',
      sub: 'pinned release + patches', tech: ['Turtle', 'SHACL', 'release assets'], path: 'vendor/open-pulse-ontology/src/ontology/',
      desc: 'The open-pulse-ontology release pinned in config/ontology.lock.json (v3.0.0), fetched into the ignored vendor/ directory with ontology/patches/*.patch applied on top. gme-api loads the raw and canonical shape sets from here at validation time.',
      notes: ['Shape graphs are cached per process (lru_cache): restart to pick up new TTL.', 'The production image ships the pinned shapes with ontology/patches/ applied (tools/image/Dockerfile), so shacl_gate validates against the v3 shapes there too; the build fails when prepare_ontology.py has not run.', 'Patches that landed in an upstream release must be deleted in the same commit as the re-pin.'] },

    // ── gme-api components ──────────────────────────────────────────────────
    { id: 'http-api', parent: 'api', type: 'component', name: 'api/', tag: 'COMPONENT · FASTAPI ROUTER', sub: 'routes · auth · async jobs',
      path: 'git_metadata_extractor/api/', icon: 'api',
      desc: 'The /v2 HTTP surface: extract (async and sync), jobs, cancel, crawl status, graph read endpoints, cache clear and health. Every route except /, /docs and /v2/health depends on verify_token.',
      notes: ['No endpoint accepts a SPARQL string: a security property asserted by test_no_endpoint_accepts_a_sparql_string.', 'Auto-ingest (ensure-indexed) is opt-in per GitHub entity type.'] },
    { id: 'job-lifecycle', parent: 'api', type: 'component', name: 'Job lifecycle', tag: 'ENUM · STATE MACHINE', sub: 'V2ExtractJobStatus',
      path: 'git_metadata_extractor/api_models/contracts.py', line: 190,
      desc: 'Status of an async extraction job, stored in the job record. Terminal states are completed, failed and cancelled.',
      notes: ['A pending job whose worker died stays pending: the stale check only looks at running jobs.'] },
    { id: 'extraction-svc', parent: 'api', type: 'component', name: 'services/extraction.py', tag: 'COMPONENT · USE CASE', sub: 'cache · chain order · response',
      path: 'git_metadata_extractor/services/extraction.py',
      desc: 'Transport-independent extraction use case: per-request scopes, URL classification, pipeline-cache lookup and write, the orchestrator call, the order of the stage chains, and response assembly.' },
    { id: 'orchestrator', parent: 'api', type: 'component', kind: 'highlight', name: 'pipeline/orchestrator.py', tag: 'COMPONENT · AGENT PLAN',
      sub: 'plan · context · agent fan-out', path: 'git_metadata_extractor/pipeline/orchestrator.py',
      desc: 'Phase 1: runs the agent plan for the detected type (repository, user or organization): context_gather, the root agent, then fan-out stages with bounded concurrency and retries.',
      notes: ['V2_MAX_CONCURRENT_AGENTS = 8.', 'Person and org fan-outs are filtered by the GitHub account type of each handle.'] },
    { id: 'agents', parent: 'api', type: 'component', name: 'agents/', tag: 'COMPONENT', sub: 'registry · rule-based · LLM',
      path: 'git_metadata_extractor/agents/',
      desc: 'Entity generators per kind (repository, person, organization, article, membership, contribution) in a deterministic and an LLM flavour, the hybrid refiners, the LLM runtime and the agent tools.',
      notes: ['force_server_uuid: identifiers.uuid is always server-generated.', 'Stars/forks come from GitHub REST, never from the model.'] },
    { id: 'chains', parent: 'api', type: 'component', kind: 'highlight', name: 'pipeline/run.py', tag: 'COMPONENT · STAGE CHAINS',
      sub: 'post-agent stage chains', path: 'git_metadata_extractor/pipeline/run.py',
      desc: 'Phase 2: ordered chains of Stage(name, run, applies, fail_open) run by run_pipeline: reconcile, resolve, refine, validate, assemble, infer, then the payload chain that builds and projects the output.',
      notes: ['Stage names are the naming source of truth: warnings and logs derive from stage.name.', 'Gated stages record skipped; fail-open stages turn exceptions into warnings.'] },
    { id: 'stage-impl', parent: 'api', type: 'component', name: 'pipeline/stages/', tag: 'COMPONENT', sub: 'JSON-LD · projections · refine',
      path: 'git_metadata_extractor/pipeline/stages/',
      desc: 'Stage implementations the chains call: JSON-LD build, canonical and raw projection, per-source attribution, the extraction-run descriptor and the hybrid refinement stage, among others.' },
    { id: 'mapping', parent: 'api', type: 'component', name: 'mapping/', tag: 'COMPONENT · YAML ENGINE', sub: 'field mappings · policies',
      path: 'git_metadata_extractor/mapping/',
      desc: 'Versioned YAML that maps prepared source facts into agent payloads and the reconciled intermediate into raw and canonical shapes, plus typed policies (ontology routing, classification, merge).',
      notes: ['The mapping fingerprint is part of the pipeline and verdict cache keys: restart after edits.'] },
    { id: 'providers', parent: 'api', type: 'component', name: 'providers/', tag: 'COMPONENT · READ LAYER', sub: 'cache · HTTP clients',
      path: 'git_metadata_extractor/providers/',
      desc: 'Everything that reads from outside: URL classifier, SQLite cache, GitHub, ROR/ORCID/Infoscience, GIMIE, and the sources client with its per-provider retrieval adapters. Synchronous I/O is offloaded with asyncio.to_thread.' },
    { id: 'contracts', parent: 'api', type: 'component', name: 'schema/ · validation/', tag: 'COMPONENT · CONTRACTS', sub: 'JSON Schema · SHACL layers',
      path: 'git_metadata_extractor/validation/',
      desc: 'Strict and agent JSON Schemas, the models and @context generated from the ontology, the shape loaders and the layer pairing (substrate reports, canonical refuses).' },
    { id: 'store-client', parent: 'api', type: 'component', name: 'store/', tag: 'COMPONENT · WRITE LAYER', sub: 'Oxigraph client · SPARQL terms',
      path: 'git_metadata_extractor/store/',
      desc: 'HTTP client for Oxigraph (/store, /query, /update) and the one place SPARQL terms are serialised, refusing anything RDF forbids in an IRI.' },

    // http-api code
    { id: 'extract-post', parent: 'http-api', type: 'code', name: 'extract_post()', tag: 'POST /v2/extract', sub: 'classify · save job · 202',
      path: 'git_metadata_extractor/api/extract.py', line: 309,
      desc: 'Validates the URL, stores a pending job and starts the background task; answers 202 with job_id and status_url.' },
    { id: 'run-extract-job', parent: 'http-api', type: 'code', name: '_run_extract_job()', tag: 'BACKGROUND TASK', sub: 'running → completed | failed',
      path: 'git_metadata_extractor/api/extract.py', line: 61,
      desc: 'Marks the job running, keeps a 30 s heartbeat, runs the extraction and stores the result or the error. Schedules opt-in auto-ingest unless the response was a cache hit.' },
    { id: 'extract-job', parent: 'http-api', type: 'code', name: 'extract_job()', tag: 'GET /v2/jobs/{job_id}', sub: 'status + result',
      path: 'git_metadata_extractor/api/jobs.py', line: 121,
      desc: 'Returns the job record, with the result once completed. Marks a running job failed when its heartbeat is older than 600 s.' },
    { id: 'cancel-job', parent: 'http-api', type: 'code', name: 'cancel_extract_job()', tag: 'POST /v2/jobs/{id}/cancel', sub: 'task.cancel()',
      path: 'git_metadata_extractor/api/jobs.py', line: 137,
      desc: 'Cancels the background task and stores the job as cancelled; a no-op for terminal jobs.' },
    { id: 'verify-token', parent: 'http-api', type: 'code', name: 'verify_token()', tag: 'FASTAPI DEPENDENCY', sub: 'Bearer vs API_TOKEN',
      path: 'git_metadata_extractor/auth.py', line: 13,
      desc: 'Compares the bearer token with API_TOKEN using hmac.compare_digest: 503 when API_TOKEN is unset, 401 when missing or wrong. tests/v2/test_auth.py asserts every non-open route depends on it.' },
    { id: 'job-store', parent: 'http-api', type: 'code', name: 'JobStore', tag: 'CLASS', sub: 'job records in the cache',
      path: 'git_metadata_extractor/jobs.py', line: 16,
      desc: 'Persists V2ExtractJob records as rows of the provider cache under the v2-extract-job namespace.' },
    { id: 'graph-api', parent: 'http-api', type: 'code', name: 'graph_status/entity/provenance', tag: 'GET /v2/graph/*', sub: 'read the store',
      path: 'git_metadata_extractor/api/graph.py', line: 145,
      desc: 'What the store holds, one canonical entity as JSON-LD, and the provenance of chosen values. 503 without V2_SUBSTRATE_STORE_URL, 400 for an unusable IRI, 404 for an unknown entity.',
      notes: ['Fixed SPARQL text only; IRIs go through iri_term.'] },

    // job states
    { id: 'st-pending', parent: 'job-lifecycle', type: 'state', initial: true, name: 'pending', desc: 'Stored by POST /v2/extract before the task starts.', path: 'git_metadata_extractor/api/extract.py', line: 366 },
    { id: 'st-running', parent: 'job-lifecycle', type: 'state', name: 'running', desc: 'Set when the background task starts; started_at and last_heartbeat_at are written.', path: 'git_metadata_extractor/api/extract.py', line: 86 },
    { id: 'st-completed', parent: 'job-lifecycle', type: 'state', final: true, name: 'completed', desc: 'The V2ExtractResponse is stored in result.', path: 'git_metadata_extractor/api/extract.py', line: 125 },
    { id: 'st-failed', parent: 'job-lifecycle', type: 'state', final: true, name: 'failed', desc: 'An ExtractionError, an unexpected exception, or a heartbeat older than 600 s seen on a later read.', path: 'git_metadata_extractor/api/extract.py', line: 128 },
    { id: 'st-cancelled', parent: 'job-lifecycle', type: 'state', final: true, name: 'cancelled', desc: 'Via POST /v2/jobs/{id}/cancel, or app shutdown cancelling the task.', path: 'git_metadata_extractor/api/jobs.py', line: 167 },

    // extraction-svc code
    { id: 'execute-extraction', parent: 'extraction-svc', type: 'code', name: 'execute_extraction()', tag: 'ASYNC FUNCTION', sub: 'scopes · snapshots · report',
      path: 'git_metadata_extractor/services/extraction.py', line: 97,
      desc: 'Sets up request scopes (report, sources), prepares snapshots in snapshot mode, runs _execute and attaches the run report.' },
    { id: 'execute', parent: 'extraction-svc', type: 'code', name: '_execute()', tag: 'ASYNC FUNCTION', sub: 'classify · cache · plan · chains',
      path: 'git_metadata_extractor/services/extraction.py', line: 166,
      desc: 'Classifies the URL, mints run_id, looks up the pipeline cache, runs the orchestrator and the chains in order, builds the response and writes the pipeline cache when the run was complete.',
      notes: ['Cache key: URL, output format, runtime, include flags, hybrid settings, canonical/substrate flags, execution profile, tool catalog, sources backend, mapping fingerprint.', 'Not cached: incomplete hybrid refinement, source gaps, snapshot catalog ids, degraded contributor coverage, unavailable providers.'] },

    // orchestrator code
    { id: 'plan-by-type', parent: 'orchestrator', type: 'code', name: 'PLAN_BY_TYPE', tag: 'CONSTANT', sub: 'stages per detected type',
      path: 'git_metadata_extractor/pipeline/orchestrator.py', line: 130,
      desc: 'repository: context_gather, repo_agent, person, org, article, membership, contribution agents. user and organization start from person_agent or org_agent instead.' },
    { id: 'orch-execute', parent: 'orchestrator', type: 'code', name: 'PipelineOrchestrator.execute()', tag: 'ASYNC METHOD', sub: 'loop over plan stages',
      path: 'git_metadata_extractor/pipeline/orchestrator.py', line: 342,
      desc: 'Runs each plan stage in order and returns a PipelineResult with agent results, gathered context, warnings and errors. In the llm runtime a root-stage failure aborts the extraction.' },
    { id: 'gather-context', parent: 'orchestrator', type: 'code', name: 'gather_context()', tag: 'PLAN STAGE · context_gather', sub: 'README · metadata · GIMIE',
      path: 'git_metadata_extractor/pipeline/stages/context_gather.py', line: 723,
      desc: 'Collects the repository or account context every agent reads. In the llm runtime the orchestrator then runs context_summary_agent (fail-open).' },
    { id: 'execute-stage', parent: 'orchestrator', type: 'code', name: '_execute_stage()', tag: 'ASYNC METHOD', sub: 'semaphore · retry · gather',
      path: 'git_metadata_extractor/pipeline/orchestrator.py', line: 649,
      desc: 'Builds work items (one per entity), resolves the runner for each, and runs them concurrently under a semaphore with retries; exceptions become partial results.' },

    // agents code
    { id: 'registry', parent: 'agents', type: 'code', name: 'AgentRuntimeRegistry', tag: 'CLASS', sub: 'runtime → runner',
      path: 'git_metadata_extractor/agents/registry.py', line: 28,
      desc: 'Only LLM runners are registered per stage; rule_based and hybrid fall back to the rule-based runners.' },
    { id: 'rule-based', parent: 'agents', type: 'code', name: 'rule_based/', tag: 'PACKAGE', sub: 'six deterministic agents',
      path: 'git_metadata_extractor/agents/rule_based/',
      desc: 'RepositoryAgentV2, PersonAgentV2, OrganizationAgentV2, ArticleAgentV2, MembershipAgentV2, ContributionAgentV2. LLM-free; used by rule_based and hybrid.' },
    { id: 'llm-agents', parent: 'agents', type: 'code', name: 'llm/<kind>/', tag: 'PACKAGE · PYDANTIC AI', sub: 'one model run per entity',
      path: 'git_metadata_extractor/agents/llm/', variants: ['llm'],
      desc: 'LLM generators per kind plus the post-agent LLM stages (context summary, dedup, critic, link veracity, org relationships).' },
    { id: 'refiners', parent: 'agents', type: 'code', name: 'llm/refiners/', tag: 'PACKAGE · TYPED PATCHES', sub: 'whitelisted field patches',
      path: 'git_metadata_extractor/agents/llm/refiners/', variants: ['hybrid', 'llm'],
      desc: 'Typed patch contracts: organization (OrganizationType), repository (discipline, repositoryType), person (name), membership (role); extended org_resolver, rescue, discovery and repo_signals.',
      notes: ['run_refiner_prompt (refiners/input_budget.py:200) bounds evidence, tool returns and history: at most 4 requests and 8 tool calls.'] },
    { id: 'llm-runtime', parent: 'agents', type: 'code', name: 'V2LLMRuntime', tag: 'CLASS', sub: 'model config · usage limits',
      path: 'git_metadata_extractor/agents/llm/runtime.py', line: 261, variants: ['hybrid', 'llm'],
      desc: 'Resolves the model profile (agents/llm/model_config.py), checks credentials, builds the pydantic-ai Agent with tools and history processors, and runs it under request and tool-call limits.' },
    { id: 'agent-tools', parent: 'agents', type: 'code', name: 'llm/agent_tools/', tag: 'PACKAGE · TOOL FACTORIES', sub: 'RAG · ROR · ORCID · fetch',
      path: 'git_metadata_extractor/agents/llm/agent_tools/', variants: ['hybrid', 'llm'],
      desc: 'Tools exposed to models: *_rag.py retrieval over sources, ROR/ORCID/Infoscience lookups, graph neighbours, scholar snapshots (snapshot mode), DuckDuckGo and selenium_fetch.' },

    // chains code
    { id: 'run-pipeline', parent: 'chains', type: 'code', name: 'run_pipeline()', tag: 'pipeline/runner.py', sub: 'gate · time · fail-open',
      path: 'git_metadata_extractor/pipeline/runner.py', line: 62,
      desc: 'Runs a list of Stage objects in order: skipped when applies is false, completed with a duration, failed as a warning when fail_open, StageError otherwise.' },
    { id: 'reconcile-chains', parent: 'chains', type: 'code', name: 'RECONCILE · RESOLVER chains', tag: 'STAGE LISTS', sub: 'ids · links · ROR resolvers',
      path: 'git_metadata_extractor/pipeline/run.py', line: 172,
      desc: 'permissive_validation, llm_dedup [llm], reconciliation (ID canonicalisation, linkage, email anonymisation); then the company, bio and placeholder-org ROR resolvers (RESOLVER_CHAIN, run.py:308).' },
    { id: 'output-chains', parent: 'chains', type: 'code', name: 'OUTPUT · ASSEMBLED chains', tag: 'STAGE LISTS', sub: 'validate · assemble · infer',
      path: 'git_metadata_extractor/pipeline/run.py', line: 747,
      desc: 'strict_validation, output assembly, link veracity [llm]; then article and author-class validation, ownership checks and inference, dangling-ref pruning, GitHub parent orgs, org units, fork-parent stubs (ASSEMBLED_CHAIN, run.py:1401).' },
    { id: 'payload-chain', parent: 'chains', type: 'code', name: 'PAYLOAD_CHAIN', tag: 'STAGE LIST', sub: 'JSON-LD → projections → gate',
      path: 'git_metadata_extractor/pipeline/run.py', line: 1217,
      desc: 'Disciplines, concept tagging [gated], jsonld_build, substrate_projection [gated], canonical_projection, shacl_gate, extraction_run, substrate_write [gated]. Raw projection runs before canonical, which overwrites the intermediate both read.' },
    { id: 'shacl-gate', parent: 'chains', type: 'code', name: '_shacl_gate()', tag: 'STAGE · shacl_gate', sub: 'warnings only',
      path: 'git_metadata_extractor/pipeline/run.py', line: 889,
      desc: 'Validates the output against the v3 canonical shapes when the projection ran (v2.1.2 bundle otherwise). Violations become response warnings, never a refusal.' },
    { id: 'substrate-write', parent: 'chains', type: 'code', name: '_write_substrate()', tag: 'STAGE · substrate_write', sub: 'validate slices · POST quads',
      path: 'git_metadata_extractor/pipeline/run.py', line: 1090, dashed: true,
      desc: 'Folds the run descriptor and evidence into the meta graphs, validates each slice against the raw shapes (report only), and POSTs the N-Quads to Oxigraph. Fail-open: an unreachable store costs a warning.' },

    // stage-impl code
    { id: 'jsonld-build', parent: 'stage-impl', type: 'code', name: 'build_jsonld_output()', tag: 'stages/jsonld_build.py', sub: 'v2-shaped JSON-LD graph',
      path: 'git_metadata_extractor/pipeline/stages/jsonld_build.py', line: 244,
      desc: 'Builds the v2-shaped graph and keeps a private normalized projection_input for the raw mappings; strips redundant pulse:ror on ROR-identified organizations.' },
    { id: 'canonical-proj', parent: 'stage-impl', type: 'code', name: 'project_canonical()', tag: 'stages/canonical_projection.py', sub: 'v3 canonical shapes',
      path: 'git_metadata_extractor/pipeline/stages/canonical_projection.py', line: 461,
      desc: 'Projects the intermediate into the v3 canonical shapes (platform profiles, bare identifiers, deposits) and swaps in the generated @context. V2_CANONICAL_OUTPUT_ENABLED, default true.' },
    { id: 'substrate-proj', parent: 'stage-impl', type: 'code', name: 'build_substrate()', tag: 'stages/substrate.py', sub: 'raw slices per platform',
      path: 'git_metadata_extractor/pipeline/stages/substrate.py', line: 238, dashed: true,
      desc: 'Projects the intermediate into raw shapes, splits each entity by source (source_attribution.py) and groups nodes into one named graph per pulse:ExtractionOutput plus the run meta graph. V2_SUBSTRATE_ENABLED, default false.' },
    { id: 'extraction-run', parent: 'stage-impl', type: 'code', name: 'build_extraction_run()', tag: 'stages/extraction_run.py', sub: 'ExtractionRun + SoftwareAgent',
      path: 'git_metadata_extractor/pipeline/stages/extraction_run.py', line: 62,
      desc: 'Describes the run as pulse:ExtractionRun and prov:SoftwareAgent, returned beside output as extraction_run.' },
    { id: 'refine-stage', parent: 'stage-impl', type: 'code', name: 'run_refine_with_llm_stage()', tag: 'STAGE · refine_with_llm', sub: 'bounded typed patches',
      path: 'git_metadata_extractor/pipeline/stages/refine_with_llm.py', line: 2217, variants: ['hybrid'],
      desc: 'Hybrid only. Selects up to V2_HYBRID_MAX_ENTITIES (12) entities missing whitelisted fields, runs the refiners on a deep copy under V2_HYBRID_TIMEOUT_SECONDS (60), applies accepted patches and copies them back in one step.',
      notes: ['Timeout: the deterministic graph is kept and the pipeline cache is not written.', 'V2_HYBRID_EXTENDED_ENABLED=false keeps resolver, rescue, discovery and signals passes off.'] },

    // mapping code
    { id: 'mapping-engine', parent: 'mapping', type: 'code', name: 'mapping_manifest()', tag: 'mapping/engine.py', sub: 'parse · check · fingerprint',
      path: 'git_metadata_extractor/mapping/engine.py', line: 159,
      desc: 'Loads every mapping and policy YAML, checks target properties against the generated contracts, and returns the fingerprint used in cache keys.' },
    { id: 'mapping-config', parent: 'mapping', type: 'code', name: 'mapping/config/', tag: 'YAML', sub: 'per source and entity',
      path: 'git_metadata_extractor/mapping/config/',
      desc: 'github/, orcid/, ror/, infoscience/ enrich source fields; agent/ builds payloads; raw/ and canonical/ define projections. README.txt is the editing guide.' },
    { id: 'merge-yaml', parent: 'mapping', type: 'code', name: 'policies/merge.yaml', tag: 'YAML · POLICY', sub: 'union · select · max · min',
      path: 'git_metadata_extractor/mapping/config/policies/merge.yaml',
      desc: 'The unifier dispositions per canonical property: per_run (pulse:partOfRun), union, select, max (contributionCount, lastContributionDate), min (firstContributionDate).' },

    // providers code
    { id: 'classifier', parent: 'providers', at: [0, 0], type: 'code', name: 'classify_github_url()', tag: 'providers/detection/', sub: 'repository · user · org',
      path: 'git_metadata_extractor/providers/detection/github_url_classifier.py', line: 154,
      desc: 'Normalizes the URL and decides the detected type; a bare github.com/<name> is probed against the GitHub users API (cached per process).' },
    { id: 'provider-cache', parent: 'providers', at: [1, 0], type: 'code', name: 'ProviderCache', tag: 'CLASS · providers/cache.py', sub: 'get · set · make_key',
      path: 'git_metadata_extractor/providers/cache.py', line: 55,
      desc: 'SQLite key-value store with TTL. make_key hashes (namespace, name, params) with sha256; every cache in the service is a namespace of the same table.' },
    { id: 'github-provider', parent: 'providers', at: [0, 1], type: 'code', name: 'RealGitHubProvider', tag: 'CLASS', sub: 'repos · users · contributors',
      path: 'git_metadata_extractor/providers/github_provider.py', line: 491,
      desc: 'GitHub REST client with a token pool. GraphQL user and org parsers live in providers/github_accounts/.',
      notes: ['An explicit oversized contributor-history refusal allows up to three recent-commit pages: a partial sample, not a full history.'] },
    { id: 'registry-clients', parent: 'providers', at: [2, 1], type: 'code', name: 'ROR · ORCID · Infoscience', tag: 'CLASSES', sub: 'direct registry lookups',
      path: 'git_metadata_extractor/providers/ror_provider.py', line: 175,
      desc: 'RealRORProvider, the ORCID provider (providers/orcid_provider.py, OAuth in orcid_oauth.py) and the Infoscience client (providers/infoscience.py). In snapshot mode, snapshot adapters (providers/snapshot.py) replace them.' },
    { id: 'gimie-client', parent: 'providers', at: [1, 1], type: 'code', name: 'extract_gimie_via_api()', tag: 'providers/gimie_api_client.py', sub: 'Turtle → JSON-LD',
      path: 'git_metadata_extractor/providers/gimie_api_client.py', line: 56,
      desc: 'Calls the GIMIE sidecar and converts its Turtle to JSON-LD with rdflib.' },
    { id: 'remote-retrieval', parent: 'providers', at: [3, 0], type: 'code', name: 'RemoteRetrievalProvider', tag: 'CLASS · *_rag.py adapters', sub: 'per-provider retrieval',
      path: 'git_metadata_extractor/providers/_remote_retrieval.py', line: 17,
      desc: 'Base of the *_rag.py adapters (ORCID, ROR, Infoscience, OpenAlex, Zenodo, EPFL Graph, …). Each can be switched off with V2_<NAME>_RAG_ENABLED.' },
    { id: 'sources-client', parent: 'providers', at: [2, 0], type: 'code', name: 'SourcesClient', tag: 'CLASS · sources_service.py', sub: 'bearer HTTP to sources',
      path: 'git_metadata_extractor/providers/sources_service.py', line: 219,
      desc: 'httpx client for sources (SOURCES_API_URL, SOURCES_API_TOKEN): retrieve, operation, search, manifest, and the snapshot endpoints when source_mode is snapshot. Redirects are not followed.' },

    // contracts code
    { id: 'strict-schemas', parent: 'contracts', type: 'code', name: 'schema/json/strict/', tag: 'JSON SCHEMA', sub: 'six entity schemas',
      path: 'git_metadata_extractor/schema/json/strict/',
      desc: 'Strict per-entity JSON Schemas of the intermediate, opened at runtime by strict_validation. The agent (permissive) schemas sit beside them in schema/json/agent/.' },
    { id: 'generated', parent: 'contracts', type: 'code', name: 'schema/generated/', tag: 'GENERATED · DO NOT EDIT', sub: 'context · models · enums',
      path: 'git_metadata_extractor/schema/generated/',
      desc: 'Generated from the pinned ontology by generate_from_ontology.py: context.jsonld, raw.py, canonical.py, provenance.py (MODELS_BY_TARGET_CLASS, SINGLE_VALUED_BY_TARGET_CLASS) and enumerations.py.' },
    { id: 'shape-loaders', parent: 'contracts', type: 'code', name: 'load_canonical_shapes_graph()', tag: 'validation/ontology.py', sub: 'TTL → rdflib, cached',
      path: 'git_metadata_extractor/validation/ontology.py', line: 116,
      desc: 'Loads the canonical shape set (4 files) and, through load_raw_shapes_graph (line 100), the raw set (5 files) from the vendored ontology; the v2.1.2 bundle is the fallback.' },
    { id: 'shacl-validator', parent: 'contracts', type: 'code', name: 'SHACLValidator', tag: 'CLASS · pyshacl', sub: 'validate_graph(), rdfs inference',
      path: 'git_metadata_extractor/validation/shacl_validation.py', line: 51,
      desc: 'Merges data and shapes and runs pyshacl with RDFS inference.' },
    { id: 'layers', parent: 'contracts', type: 'code', name: 'validate_layer()', tag: 'validation/layers.py', sub: 'reports raw · refuses canonical',
      path: 'git_metadata_extractor/validation/layers.py', line: 232,
      desc: 'Pairs each layer with its shapes. validate_substrate validates one named graph at a time (slice + meta + types); enforce_canonical raises before anything is published.' },

    // store-client code
    { id: 'oxigraph-store', parent: 'store-client', type: 'code', name: 'OxigraphStore', tag: 'CLASS', sub: 'load_nquads · select · update',
      path: 'git_metadata_extractor/store/oxigraph.py', line: 57,
      desc: 'POST /store with an N-Quads body and no graph parameter, POST /query, POST /update; raises StoreUnavailableError or StoreWriteError.' },
    { id: 'iri-term', parent: 'store-client', type: 'code', name: 'iri_term()', tag: 'store/terms.py', sub: 'refuse, never escape',
      path: 'git_metadata_extractor/store/terms.py', line: 40,
      desc: 'Serialises an IRI for SPARQL and refuses empty strings, whitespace and <>"{}|^`\\ instead of escaping them; the only place an injection could happen.' },

    // sources components (paths in open-pulse-sources at the locked revision)
    { id: 'src-retrieval', parent: 'sources', type: 'component', name: 'Retrieval API', tag: 'POST /v2/retrieval/*', sub: 'search · hydrate · lineage',
      url: 'https://github.com/sdsc-ordes/open-pulse-sources/blob/57dc161db63e82dd9f26017fc846e9001a741eff/open_pulse_sources/service/retrieval.py#L32',
      desc: 'Bounded per-provider search, hydration (fetch_chunks, fetch_records) and lineage, plus federated search. Providers are loaded lazily with their RCP embed and rerank clients.' },
    { id: 'src-extractor', parent: 'sources', type: 'component', name: 'Extractor operations', tag: 'POST /v2/extractor/*', sub: 'lookups · concepts · ingest',
      url: 'https://github.com/sdsc-ordes/open-pulse-sources/blob/57dc161db63e82dd9f26017fc846e9001a741eff/open_pulse_sources/service/extractor.py#L24',
      desc: 'Bounded source facts for the extractor: category ancestors, Infoscience acronyms, Zenodo communities, EPFL Graph concepts and related items, and ensure-indexed (202) for GitHub repos, users and orgs.' },
    { id: 'src-indices', parent: 'sources', type: 'component', name: 'Index management', tag: '/v2/indices/*', sub: 'ingest jobs · compact · reset',
      url: 'https://github.com/sdsc-ordes/open-pulse-sources/blob/57dc161db63e82dd9f26017fc846e9001a741eff/open_pulse_sources/service/api.py#L149',
      desc: 'Per-index ingest and search, freshness, compact, stats and reset, with jobs tracked in a SQLite job store.' },
    { id: 'src-pipelines', parent: 'sources', type: 'component', name: 'Index pipelines', tag: 'index/<name>/', sub: 'fetch → DuckDB → embed → Qdrant',
      url: 'https://github.com/sdsc-ordes/open-pulse-sources/tree/57dc161db63e82dd9f26017fc846e9001a741eff/open_pulse_sources/index',
      desc: 'One pipeline per index (about 30): upstream client, DuckDB storage, chunking and embedding, Qdrant collection; read-only .ro.duckdb copies are published for readers.' },
    { id: 'src-snapshots', parent: 'sources', type: 'component', name: 'Snapshot queries', tag: '/v2/snapshots · scholar', sub: 'SPARQL over .rete files',
      url: 'https://github.com/sdsc-ordes/open-pulse-sources/blob/57dc161db63e82dd9f26017fc846e9001a741eff/open_pulse_sources/service/snapshots.py#L32',
      desc: 'Snapshot mode: SPARQL templates over local read-only .rete files (ROR, ORCID, Infoscience), and the scholar catalog (/v2/scholar-snapshots) doing remote range reads, each in a rete subprocess.',
      notes: ['Snapshot mode is strict: never a silent fallback to live scholarly APIs.'] },
    { id: 'src-mcp', parent: 'sources', type: 'component', name: 'MCP server', tag: 'MCP · /mcp/', sub: 'read-only tool catalog',
      url: 'https://github.com/sdsc-ordes/open-pulse-sources/blob/57dc161db63e82dd9f26017fc846e9001a741eff/open_pulse_sources/mcp_server/server.py#L80',
      desc: 'Stateless read-only MCP on the same port and bearer token. GME itself keeps using HTTP adapters; MCP is for external agent clients.' },

    // unify-cli components
    { id: 'unify-script', parent: 'unify-cli', type: 'component', name: 'scripts/v2/unify.py', tag: 'COMPONENT · CLI ENTRY', sub: 'flags · exit codes',
      path: 'scripts/v2/unify.py', line: 150,
      desc: 'Parses --dry-run, --no-enforce and --no-provenance, checks the store answers, runs unify_store and maps failures to exit codes.' },
    { id: 'unify-runner', parent: 'unify-cli', type: 'component', name: 'unify/runner.py', tag: 'COMPONENT', sub: 'read · decide · write',
      path: 'git_metadata_extractor/unify/runner.py',
      desc: 'Reads the substrate, unifies records per type, builds the canonical document and writes both graphs.' },
    { id: 'identity-merge', parent: 'unify-cli', type: 'component', name: 'cluster · merge · remap', tag: 'COMPONENT · TYPE-AGNOSTIC', sub: 'union-find · dispositions',
      path: 'git_metadata_extractor/unify/',
      desc: 'cluster.py: union-find over match keys (same IRI always clusters, a stronger key can veto). merge.py: union, select, max/min with a Selection explaining each choice. remap.py: rewrite references after a rename.' },
    { id: 'merge-policy', parent: 'unify-cli', type: 'component', name: 'unify/policy.py', tag: 'COMPONENT · PER-TYPE POLICY', sub: 'match keys · dispositions',
      path: 'git_metadata_extractor/unify/policy.py', line: 138,
      desc: 'MergePolicy: typed view of policies/merge.yaml. A capped property marked union is forced to select; single_valued_for reads the generated per-type cap sets.' },
    { id: 'prov-writer', parent: 'unify-cli', type: 'component', name: 'unify/provenance.py', tag: 'COMPONENT · RDF-STAR', sub: 'contested choices → prov',
      path: 'git_metadata_extractor/unify/provenance.py', line: 408,
      desc: 'Upserts RDF-star annotations for contested selections (counts and first-seen dates carried forward) and the samePersonAs / sameOrganizationAs links, as INSERT DATA text.',
      notes: ['graph:prov is store-only: rdflib 6.3.2 cannot serialise and pyshacl cannot validate quoted triples.'] },
    { id: 'unify-store', parent: 'unify-runner', type: 'code', name: 'unify_store()', tag: 'ASYNC FUNCTION', sub: 'entry point',
      path: 'git_metadata_extractor/unify/runner.py', line: 306,
      desc: 'Loads the default policy, reads the substrate, unifies, returns early on dry-run, then writes canonical and provenance.' },
    { id: 'read-substrate', parent: 'unify-runner', type: 'code', name: 'read_substrate()', tag: 'ASYNC FUNCTION', sub: 'SELECT output graphs',
      path: 'git_metadata_extractor/unify/runner.py', line: 118,
      desc: 'One SELECT over every graph whose IRI starts with urn:pulse:output: (meta and evidence graphs excluded), one Record per graph and subject.' },
    { id: 'write-canonical', parent: 'unify-runner', type: 'code', name: 'write_canonical()', tag: 'ASYNC FUNCTION', sub: 'validate, then DROP + load',
      path: 'git_metadata_extractor/unify/runner.py', line: 268,
      desc: 'Runs enforce_canonical first; only a conforming graph replaces urn:pulse:graph:canonical. Inferred: DROP and reload are two HTTP calls, so a failed load after the DROP leaves the graph empty.' },

    // toolchain components
    { id: 'prepare-ontology', parent: 'toolchain', type: 'component', name: 'prepare_ontology.py', tag: 'just ontology-prepare', sub: 'pin · patch · check',
      path: 'scripts/v2/prepare_ontology.py', line: 203,
      desc: 'Downloads the release assets named in config/ontology.lock.json, refuses a file whose SHA-256 differs, rewrites the working files from them and applies ontology/patches/*.patch; --check (just ontology-check) verifies the result offline, --pin moves the lock. Exit 1 when a patch no longer applies.' },
    { id: 'generate-models', parent: 'toolchain', type: 'component', name: 'generate_from_ontology.py', tag: 'just ontology-models-generate', sub: 'models · @context · enums',
      path: 'scripts/v2/generate_from_ontology.py', line: 468,
      desc: 'Reads shapes, enumerations and the version from the prepared ontology and writes schema/generated/*, then ruff. --check (just ontology-models-check, run in CI) fails on stale files.' },
    { id: 'mapping-check', parent: 'toolchain', type: 'component', name: 'mapping --check', tag: 'python -m …mapping', sub: 'targets · policies',
      path: 'git_metadata_extractor/mapping/__main__.py', line: 17,
      desc: 'Validates every mapping target against the generated contracts and the three policies against the shapes; prints the fingerprint on success, a traceback on failure.' },
    { id: 'ontology-tests', parent: 'toolchain', type: 'component', name: 'ontology tests', tag: 'PYTEST · just test', sub: 'caps · shapes · context',
      path: 'tests/v2/test_unify_policy.py',
      desc: 'test_unify_policy (caps vs merge.yaml), test_ontology_reader (the ten canonical shapes, version v3.*), test_generated_jsonld_context, test_generated_enumerations, test_validation_layers. They skip when the ontology is not prepared.' },
    { id: 'conformance', parent: 'toolchain', type: 'component', name: 'canonical_conformance.py', tag: 'SCRIPT', sub: 'corpus vs layer shapes',
      path: 'scripts/v2/canonical_conformance.py', line: 233,
      desc: 'Re-projects saved job records and validates them with the live validator per layer (canonical, raw, substrate); reports conforming counts, violations and stranded entities.',
      notes: ['Always exits 0: compare with the baselines (120/120 canonical, 119/119 substrate, 0 stranded).'] },
    { id: 'explain-ontology', parent: 'toolchain', type: 'component', name: 'ontology_page.py', tag: 'just explain-ontology', sub: 'HTML explainer',
      path: 'scripts/explain/ontology_page.py', line: 580,
      desc: 'Writes data/explain/ontology.html: layers, every shape with cardinalities, enumerations, merge dispositions; warns when the ontology is not prepared. With --docs (just docs-ontology) it writes the copy the docs publish, docs/architecture/ontology/index.html, with no timestamp; a test fails while it is stale.' }
  ],

  edges: [
    // people
    { from: 'client', to: 'extract-post', label: 'POST /v2/extract', kind: 'accent', summary: 'HTTPS · Bearer token', icon: 'world-www' },
    { from: 'client', to: 'extract-job', label: 'GET /v2/jobs/{id}', kind: 'accent', summary: 'HTTPS · Bearer token' },
    { from: 'client', to: 'cancel-job', label: 'cancel job', summary: 'HTTPS · Bearer token' },
    { from: 'client', to: 'graph-api', label: 'GET /v2/graph/*', kind: 'accent', summary: 'HTTPS · Bearer token' },
    { from: 'developer', to: 'unify-script', label: 'unify.py <store>', kind: 'accent' },
    { from: 'developer', to: 'prepare-ontology', label: 'just ontology-prepare', summary: 'just recipes · scripts' },
    { from: 'developer', to: 'generate-models', label: 'regenerate models', summary: 'just recipes · scripts' },
    { from: 'developer', to: 'mapping-check', label: 'mapping --check', summary: 'just recipes · scripts' },
    { from: 'developer', to: 'ontology-tests', label: 'just test', summary: 'just recipes · scripts' },
    { from: 'developer', to: 'conformance', label: 'run on a corpus', summary: 'just recipes · scripts' },
    { from: 'developer', to: 'explain-ontology', label: 'just explain-ontology', summary: 'just recipes · scripts' },
    { from: 'developer', to: 'src-mcp', label: 'MCP tools', dashed: true },

    // http-api
    { from: 'extract-post', to: 'verify-token', label: 'checks token' },
    { from: 'extract-job', to: 'verify-token', label: 'checks token' },
    { from: 'cancel-job', to: 'verify-token', label: 'checks token' },
    { from: 'graph-api', to: 'verify-token', label: 'checks token' },
    { from: 'extract-post', to: 'classifier', label: 'classify URL' },
    { from: 'extract-post', to: 'job-store', label: 'save pending' },
    { from: 'extract-post', to: 'run-extract-job', label: 'create_task()', dashed: true },
    { from: 'extract-post', to: 'st-pending', label: 'creates' },
    { from: 'run-extract-job', to: 'st-running', label: 'sets' },
    { from: 'run-extract-job', to: 'st-completed', label: 'sets' },
    { from: 'run-extract-job', to: 'st-failed', label: 'sets' },
    { from: 'cancel-job', to: 'st-cancelled', label: 'sets' },
    { from: 'run-extract-job', to: 'job-store', label: 'save status' },
    { from: 'extract-job', to: 'job-store', label: 'load job' },
    { from: 'cancel-job', to: 'job-store', label: 'save cancelled' },
    { from: 'job-store', to: 'provider-cache', label: 'job rows' },
    { from: 'run-extract-job', to: 'execute-extraction', label: 'execute_extraction()' },
    { from: 'run-extract-job', to: 'sources-client', label: 'ensure-indexed', dashed: true },
    { from: 'graph-api', to: 'iri-term', label: 'escape IRI' },
    { from: 'graph-api', to: 'oxigraph-store', label: 'SELECT' },

    // job lifecycle
    { from: 'st-pending', to: 'st-running', label: 'task starts' },
    { from: 'st-running', to: 'st-running', label: 'heartbeat 30 s' },
    { from: 'st-running', to: 'st-completed', label: 'result stored' },
    { from: 'st-running', to: 'st-failed', label: 'error or stale 600 s' },
    { from: 'st-running', to: 'st-cancelled', label: 'cancel or shutdown' },
    { from: 'st-pending', to: 'st-cancelled', label: 'cancel' },

    // extraction service
    { from: 'execute-extraction', to: 'execute', label: '_execute()' },
    { from: 'execute-extraction', to: 'sources-client', label: 'snapshot manifest', dashed: true },
    { from: 'execute', to: 'classifier', label: 'classify again' },
    { from: 'execute', to: 'provider-cache', label: 'pipeline cache' },
    { from: 'execute', to: 'orch-execute', label: 'execute(plan)' },
    { from: 'execute', to: 'run-pipeline', label: 'run chains' },

    // orchestrator
    { from: 'orch-execute', to: 'plan-by-type', label: 'reads plan' },
    { from: 'orch-execute', to: 'gather-context', label: 'context_gather' },
    { from: 'orch-execute', to: 'execute-stage', label: 'run stage' },
    { from: 'orch-execute', to: 'llm-agents', label: 'context summary', variants: ['llm'] },
    { from: 'execute-stage', to: 'registry', label: 'resolve_runner()' },
    { from: 'execute-stage', to: 'rule-based', label: 'run agent' },
    { from: 'execute-stage', to: 'llm-agents', label: 'run agent', variants: ['llm'] },
    { from: 'gather-context', to: 'github-provider', label: 'repo · contributors' },
    { from: 'gather-context', to: 'gimie-client', label: 'GIMIE metadata' },

    // agents
    { from: 'rule-based', to: 'registry-clients', label: 'ORCID · ROR · Infoscience' },
    { from: 'rule-based', to: 'github-provider', label: 'GitHub lookups' },
    { from: 'rule-based', to: 'remote-retrieval', label: 'index search' },
    { from: 'rule-based', to: 'mapping-engine', label: 'map prepared facts' },
    { from: 'llm-agents', to: 'llm-runtime', label: 'run prompt' },
    { from: 'llm-agents', to: 'agent-tools', label: 'tool calls' },
    { from: 'refiners', to: 'llm-runtime', label: 'run_refiner_prompt()' },
    { from: 'refiners', to: 'agent-tools', label: 'graph · snapshot tools' },
    { from: 'llm-runtime', to: 'rcp', label: 'chat completions', summary: 'HTTPS · OpenAI API' },
    { from: 'agent-tools', to: 'remote-retrieval', label: 'RAG search' },
    { from: 'agent-tools', to: 'selenium', label: 'fetch page', summary: 'WebDriver' },
    { from: 'agent-tools', to: 'web', label: 'DuckDuckGo search' },

    // chains
    { from: 'run-pipeline', to: 'reconcile-chains', label: 'run stages' },
    { from: 'run-pipeline', to: 'refine-stage', label: 'REFINEMENT', variants: ['hybrid'] },
    { from: 'run-pipeline', to: 'output-chains', label: 'run stages' },
    { from: 'run-pipeline', to: 'payload-chain', label: 'run stages' },
    { from: 'reconcile-chains', to: 'registry-clients', label: 'ROR resolvers' },
    { from: 'reconcile-chains', to: 'llm-agents', label: 'llm_dedup', variants: ['llm'] },
    { from: 'output-chains', to: 'strict-schemas', label: 'strict validation' },
    { from: 'output-chains', to: 'llm-agents', label: 'link veracity', variants: ['llm'] },
    { from: 'payload-chain', to: 'jsonld-build', label: 'build JSON-LD' },
    { from: 'payload-chain', to: 'substrate-proj', label: 'project raw', dashed: true },
    { from: 'payload-chain', to: 'canonical-proj', label: 'project canonical' },
    { from: 'payload-chain', to: 'shacl-gate', label: 'SHACL gate' },
    { from: 'payload-chain', to: 'extraction-run', label: 'describe run' },
    { from: 'payload-chain', to: 'substrate-write', label: 'write substrate', dashed: true },
    { from: 'shacl-gate', to: 'shacl-validator', label: 'validate_graph()' },
    { from: 'shacl-gate', to: 'shape-loaders', label: 'canonical shapes' },
    { from: 'substrate-write', to: 'layers', label: 'validate slices' },
    { from: 'substrate-write', to: 'oxigraph-store', label: 'load_nquads()' },

    // stage implementations
    { from: 'refine-stage', to: 'refiners', label: 'refine entity' },
    { from: 'refine-stage', to: 'remote-retrieval', label: 'EPFL Graph hits' },
    { from: 'refine-stage', to: 'research', label: 'OpenAlex DOI', dashed: true },
    { from: 'canonical-proj', to: 'mapping-engine', label: 'canonical YAML' },
    { from: 'canonical-proj', to: 'generated', label: 'generated @context' },
    { from: 'substrate-proj', to: 'mapping-engine', label: 'raw YAML' },

    // contracts and mapping
    { from: 'layers', to: 'shape-loaders', label: 'layer shapes' },
    { from: 'shape-loaders', to: 'ontology', label: 'reads TTL', summary: 'loads shapes (file)' },
    { from: 'mapping-engine', to: 'mapping-config', label: 'loads YAML' },
    { from: 'mapping-engine', to: 'generated', label: 'target contracts' },

    // providers
    { from: 'provider-cache', to: 'cache', label: 'SQLite · WAL', icon: 'sql' },
    { from: 'github-provider', to: 'github', label: 'REST · GraphQL', summary: 'HTTPS' },
    { from: 'classifier', to: 'github', label: 'GET /users/{name}', summary: 'HTTPS' },
    { from: 'registry-clients', to: 'registries', label: 'REST lookups' },
    { from: 'gimie-client', to: 'gimie', label: 'GET /gimie/ttl/…' },
    { from: 'remote-retrieval', to: 'sources-client', label: 'retrieve()' },
    { from: 'sources-client', to: 'src-retrieval', label: 'POST /v2/retrieval', summary: 'HTTP · Bearer token' },
    { from: 'sources-client', to: 'src-extractor', label: 'POST /v2/extractor', summary: 'HTTP · Bearer token' },
    { from: 'sources-client', to: 'src-snapshots', label: 'snapshot mode', dashed: true, summary: 'HTTP · Bearer token' },
    { from: 'oxigraph-store', to: 'oxigraph', label: '/store · /query', summary: 'SPARQL over HTTP' },

    // other containers
    { from: 'gimie', to: 'github', label: 'GitHub API' },
    { from: 'selenium', to: 'web', label: 'loads pages' },

    // sources
    { from: 'src-retrieval', to: 'indices', label: 'vector + record reads' },
    { from: 'src-retrieval', to: 'rcp', label: 'embed · rerank' },
    { from: 'src-extractor', to: 'indices', label: 'DuckDB lookups' },
    { from: 'src-extractor', to: 'src-indices', label: 'queue ingest job', dashed: true },
    { from: 'src-indices', to: 'src-pipelines', label: 'run ingest' },
    { from: 'src-pipelines', to: 'research', label: 'harvest' },
    { from: 'src-pipelines', to: 'registries', label: 'harvest' },
    { from: 'src-pipelines', to: 'github', label: 'harvest' },
    { from: 'src-pipelines', to: 'rcp', label: 'embed chunks' },
    { from: 'src-pipelines', to: 'indices', label: 'write DuckDB · Qdrant' },
    { from: 'src-pipelines', to: 'selenium', label: 'SWISSUbase scrape', dashed: true },
    { from: 'src-snapshots', to: 'indices', label: 'local .rete' },
    { from: 'src-snapshots', to: 'research', label: 'remote .rete reads' },
    { from: 'src-mcp', to: 'registries', label: 'live lookups' },
    { from: 'src-mcp', to: 'github', label: 'live lookups' },

    // unifier
    { from: 'unify-script', to: 'unify-store', label: 'unify_store()' },
    { from: 'unify-store', to: 'read-substrate', label: 'read' },
    { from: 'unify-store', to: 'identity-merge', label: 'cluster · merge' },
    { from: 'unify-store', to: 'write-canonical', label: 'write' },
    { from: 'unify-store', to: 'prov-writer', label: 'write_provenance()' },
    { from: 'identity-merge', to: 'merge-policy', label: 'disposition()' },
    { from: 'merge-policy', to: 'merge-yaml', label: 'loads merge.yaml', dashed: true, summary: 'reads package config' },
    { from: 'read-substrate', to: 'oxigraph', label: 'SELECT output graphs', summary: 'SPARQL over HTTP' },
    { from: 'write-canonical', to: 'oxigraph', label: 'DROP + load', summary: 'SPARQL over HTTP' },
    { from: 'write-canonical', to: 'ontology', label: 'canonical shapes' },
    { from: 'prov-writer', to: 'oxigraph', label: 'INSERT DATA <<s p o>>', summary: 'SPARQL over HTTP' },

    // toolchain
    { from: 'prepare-ontology', to: 'ontology-upstream', label: 'download release assets' },
    { from: 'prepare-ontology', to: 'ontology', label: 'apply patches' },
    { from: 'generate-models', to: 'ontology', label: 'read shapes' },
    { from: 'generate-models', to: 'generated', label: 'writes models', dashed: true, summary: 'dev time: code and config' },
    { from: 'mapping-check', to: 'mapping-engine', label: 'mapping_manifest()', dashed: true, summary: 'dev time: code and config' },
    { from: 'ontology-tests', to: 'ontology', label: 'shape caps' },
    { from: 'ontology-tests', to: 'merge-yaml', label: 'dispositions', dashed: true, summary: 'dev time: code and config' },
    { from: 'conformance', to: 'canonical-proj', label: 'project corpus', dashed: true, summary: 'dev time: code and config' },
    { from: 'conformance', to: 'ontology', label: 'layer shapes' },
    { from: 'explain-ontology', to: 'ontology', label: 'shapes · enums' },
    { from: 'explain-ontology', to: 'merge-yaml', label: 'merge policy', dashed: true, summary: 'dev time: code and config' }
  ],

  scenarios: [
    { id: 'extract-job', name: 'Extract job end to end', icon: 'tabler:player-play',
      desc: 'An asynchronous rule-based extraction of a repository URL, from POST to the completed job record.',
      actor: 'client',
      goal: 'Get the Open Pulse graph for one GitHub repository, user or organization URL.',
      trigger: 'POST /v2/extract with a source_url (api/extract.py:303).',
      preconditions: [
        'API_TOKEN is set on the server and sent as a Bearer token: 503 when unset, 401 when missing or wrong (auth.py:25-44).',
        'source_url is a GitHub repository, user or organization URL: 422 otherwise (api/extract.py:320-341).',
        'The provider cache is enabled, since jobs live in it: 503 otherwise (api/extract.py:344-353).'
      ],
      outcome: 'The job record is completed and its result holds output (v3 canonical JSON-LD), extraction_run and stats; the response is cached under the pipeline key.',
      steps: [
        { from: 'client', to: 'extract-post', label: 'POST /v2/extract {source_url}', writes: ['api-extract-request'] },
        { from: 'extract-post', to: 'verify-token', label: 'verify_token(): Bearer vs API_TOKEN' },
        { from: 'extract-post', to: 'classifier', label: 'classify_github_url()', reads: ['api-extract-request.source_url'] },
        { from: 'extract-post', to: 'job-store', label: 'JobStore.set(status=pending)', writes: ['api-extract-job'] },
        { from: 'job-store', to: 'provider-cache', label: 'set(v2-extract-job key)' },
        { from: 'provider-cache', to: 'cache', label: 'INSERT OR REPLACE INTO responses', writes: ['responses'] },
        { from: 'extract-post', to: 'client', label: '202 {job_id, status_url}', reply: true, reads: ['api-job-accepted'] },
        { from: 'extract-post', to: 'run-extract-job', label: 'asyncio.create_task()' },
        { from: 'run-extract-job', to: 'job-store', label: 'status=running, heartbeat', writes: ['api-extract-job.status', 'api-extract-job.started_at', 'api-extract-job.last_heartbeat_at'] },
        { from: 'run-extract-job', to: 'execute-extraction', label: 'execute_extraction(options)' },
        { from: 'execute-extraction', to: 'execute', label: '_execute()' },
        { from: 'execute', to: 'provider-cache', label: 'get(pipeline key): miss', reads: ['responses.key'] },
        { from: 'execute', to: 'orch-execute', label: 'execute(PLAN_BY_TYPE[type])' },
        { from: 'orch-execute', to: 'gather-context', label: 'context_gather' },
        { from: 'gather-context', to: 'github-provider', label: 'repo, README, contributors' },
        { from: 'github-provider', to: 'github', label: 'REST + GraphQL' },
        { from: 'gather-context', to: 'gimie-client', label: 'extract_gimie()' },
        { from: 'gimie-client', to: 'gimie', label: 'GET /gimie/ttl/{repo}' },
        { from: 'orch-execute', to: 'execute-stage', label: 'root agent, then fan-out stages' },
        { from: 'execute-stage', to: 'registry', label: 'resolve_runner(stage, runtime)' },
        { from: 'execute-stage', to: 'rule-based', label: 'run agents (semaphore of 8)' },
        { from: 'rule-based', to: 'registry-clients', label: 'ORCID · ROR · Infoscience' },
        { from: 'registry-clients', to: 'registries', label: 'REST lookups' },
        { from: 'rule-based', to: 'mapping-engine', label: 'YAML: prepared facts → payload' },
        { from: 'execute', to: 'run-pipeline', label: 'run_pipeline(each chain)' },
        { from: 'run-pipeline', to: 'reconcile-chains', label: 'reconcile ids · ROR resolvers' },
        { from: 'run-pipeline', to: 'output-chains', label: 'validate · assemble · infer' },
        { from: 'output-chains', to: 'strict-schemas', label: 'strict validation per entity', reads: ['strict-repository', 'strict-person', 'strict-organization'] },
        { from: 'run-pipeline', to: 'payload-chain', label: 'PAYLOAD_CHAIN' },
        { from: 'payload-chain', to: 'jsonld-build', label: 'build_jsonld_output()' },
        { from: 'payload-chain', to: 'canonical-proj', label: 'project_canonical()', writes: ['software-source-code', 'person', 'org-organization', 'pulse-contribution', 'pulse-platform-profile'] },
        { from: 'payload-chain', to: 'shacl-gate', label: '_shacl_gate()' },
        { from: 'shacl-gate', to: 'shape-loaders', label: 'load canonical shapes' },
        { from: 'shape-loaders', to: 'ontology', label: 'read TTL (cached per process)' },
        { from: 'shacl-gate', to: 'shacl-validator', label: 'validate_graph(): warnings only' },
        { from: 'payload-chain', to: 'extraction-run', label: 'build_extraction_run()', writes: ['pulse-extraction-run', 'prov-software-agent'] },
        { from: 'execute', to: 'provider-cache', label: 'set(pipeline key, response)', writes: ['responses', 'api-extract-response'] },
        { from: 'run-extract-job', to: 'job-store', label: 'status=completed + result', writes: ['api-extract-job.status', 'api-extract-job.result', 'api-extract-job.completed_at'] },
        { from: 'client', to: 'extract-job', label: 'GET /v2/jobs/{job_id}' },
        { from: 'extract-job', to: 'job-store', label: 'JobStore.get()', reads: ['api-extract-job'] },
        { from: 'extract-job', to: 'client', label: '200 V2ExtractJob {result}', reply: true, reads: ['api-extract-job', 'api-extract-response.output'] }
      ] },

    { id: 'cache-hit', name: 'Pipeline cache hit', icon: 'tabler:bolt',
      desc: 'The same request again: the stored response is returned with a new run id and nothing else runs.',
      actor: 'client',
      goal: 'Get the graph for a URL that was already extracted with the same options, without re-running the pipeline.',
      trigger: 'POST /v2/extract for a source_url and options whose pipeline key is already cached.',
      preconditions: [
        'V2_PIPELINE_CACHE_ENABLED (default true) and the request does not set refresh=true (services/extraction.py:236-242, cache.py:33).',
        'Not snapshot mode with a runtime other than rule_based, and no source gaps.',
        'The key matches: URL, output format, runtime, include flags, hybrid settings, canonical/substrate flags, mapping fingerprint (services/extraction.py:245-270).'
      ],
      outcome: 'The job completes with the stored response, a fresh run_id and run_report.status=cache_hit. No agents or chains run, nothing is written to Oxigraph, auto-ingest is skipped.',
      steps: [
        { from: 'client', to: 'extract-post', label: 'POST /v2/extract (same URL + options)', writes: ['api-extract-request'] },
        { from: 'extract-post', to: 'verify-token', label: 'verify_token()' },
        { from: 'extract-post', to: 'job-store', label: 'JobStore.set(status=pending)', writes: ['api-extract-job'] },
        { from: 'extract-post', to: 'client', label: '202 {job_id, status_url}', reply: true, reads: ['api-job-accepted'] },
        { from: 'extract-post', to: 'run-extract-job', label: 'asyncio.create_task()' },
        { from: 'run-extract-job', to: 'execute-extraction', label: 'execute_extraction()' },
        { from: 'execute-extraction', to: 'execute', label: '_execute()' },
        { from: 'execute', to: 'classifier', label: 'classify_github_url()' },
        { from: 'execute', to: 'provider-cache', label: 'get(make_key("pipeline", "extract", …))', reads: ['responses.key'] },
        { from: 'provider-cache', to: 'cache', label: 'SELECT value, expires_at', reads: ['responses.value', 'responses.expires_at'] },
        { from: 'provider-cache', to: 'execute', label: 'stored V2ExtractResponse', reply: true, reads: ['api-extract-response'] },
        { from: 'execute', to: 'execute-extraction', label: 'cache_hit=True, new run_id', reply: true },
        { from: 'run-extract-job', to: 'job-store', label: 'status=completed + result', writes: ['api-extract-job.status', 'api-extract-job.result'] },
        { from: 'client', to: 'extract-job', label: 'GET /v2/jobs/{job_id}' },
        { from: 'extract-job', to: 'job-store', label: 'JobStore.get()', reads: ['api-extract-job'] },
        { from: 'extract-job', to: 'client', label: '200 · run_report.status=cache_hit', reply: true, reads: ['api-extract-job'] }
      ] },

    { id: 'hybrid', name: 'Hybrid LLM refinement', icon: 'tabler:sparkles',
      desc: 'Rule-based generators, then a bounded LLM pass that may only fill whitelisted fields on existing entities.',
      actor: 'client',
      goal: 'Enrich a deterministic graph with model-proposed values for a few missing fields, without letting the model create or rename entities.',
      trigger: 'POST /v2/extract with agent_runtime=hybrid.',
      preconditions: [
        'V2_HYBRID_REFINER_ENABLED (default true) (pipeline/run.py:397-398).',
        'An LLM credential for the configured profile (RCP_TOKEN by default); otherwise LLMRuntimeConfigError (agents/llm/runtime.py:282-293).'
      ],
      outcome: 'At most 12 entities get accepted values for whitelisted fields (organization type, discipline and repository type, person name, membership role). On timeout the deterministic graph is kept and the response is not cached.',
      steps: [
        { from: 'client', to: 'extract-post', label: 'POST /v2/extract agent_runtime=hybrid', writes: ['api-extract-request.agent_runtime'] },
        { from: 'extract-post', to: 'run-extract-job', label: 'asyncio.create_task()' },
        { from: 'run-extract-job', to: 'execute-extraction', label: 'execute_extraction()' },
        { from: 'execute-extraction', to: 'execute', label: '_execute()' },
        { from: 'execute', to: 'provider-cache', label: 'get(key incl. hybrid settings): miss', reads: ['responses.key'] },
        { from: 'execute', to: 'orch-execute', label: 'execute(plan)' },
        { from: 'orch-execute', to: 'execute-stage', label: 'agent stages' },
        { from: 'execute-stage', to: 'registry', label: 'resolve_runner(HYBRID): falls back' },
        { from: 'execute-stage', to: 'rule-based', label: 'run deterministic agents' },
        { from: 'execute', to: 'run-pipeline', label: 'run_pipeline(REFINEMENT_CHAIN)' },
        { from: 'run-pipeline', to: 'refine-stage', label: 'refine_with_llm, 60 s deadline' },
        { from: 'refine-stage', to: 'remote-retrieval', label: 'EPFL Graph discipline hits' },
        { from: 'remote-retrieval', to: 'sources-client', label: 'retrieve("epfl_graph", …)' },
        { from: 'sources-client', to: 'src-retrieval', label: 'POST /v2/retrieval/epfl_graph/…' },
        { from: 'src-retrieval', to: 'rcp', label: 'embed query' },
        { from: 'src-retrieval', to: 'indices', label: 'Qdrant vector search' },
        { from: 'src-retrieval', to: 'sources-client', label: 'hits', reply: true },
        { from: 'refine-stage', to: 'refiners', label: 'refine ≤ 12 selected entities', reads: ['strict-repository.pulse:discipline', 'strict-repository.pulse:repositoryType', 'strict-organization.pulse:OrganizationType', 'strict-person.schema:name', 'strict-membership.org:role'] },
        { from: 'refiners', to: 'llm-runtime', label: 'run_refiner_prompt(): ≤ 4 requests, ≤ 8 tools' },
        { from: 'llm-runtime', to: 'rcp', label: 'chat completion (gpt-oss-120b)' },
        { from: 'llm-runtime', to: 'refiners', label: 'typed Patch', reply: true },
        { from: 'refiners', to: 'refine-stage', label: 'patch, whitelisted keys only', reply: true },
        { from: 'refine-stage', to: 'run-pipeline', label: 'accepted patches copied back', reply: true, writes: ['strict-repository.pulse:discipline', 'strict-repository.pulse:repositoryType', 'strict-organization.pulse:OrganizationType', 'strict-person.schema:name', 'strict-membership.org:role'] },
        { from: 'run-pipeline', to: 'payload-chain', label: 'PAYLOAD_CHAIN as usual' },
        { from: 'execute', to: 'provider-cache', label: 'set() only if refinement complete', writes: ['responses'] },
        { from: 'run-extract-job', to: 'job-store', label: 'status=completed + result', writes: ['api-extract-job.status', 'api-extract-job.result'] }
      ] },

    { id: 'substrate-unify', name: 'Substrate write and unification', icon: 'tabler:git-merge',
      desc: 'Extractions append per-source named graphs to Oxigraph; the unifier later merges them into one validated canonical graph with provenance, which /v2/graph/* reads.',
      actor: 'developer',
      goal: 'Accumulate runs in the store and publish one canonical graph that passes the canonical shapes, with contested choices explained.',
      trigger: 'python scripts/v2/unify.py <store url>, after extractions ran with V2_SUBSTRATE_ENABLED=true.',
      preconditions: [
        'gme-api has V2_SUBSTRATE_ENABLED=true and V2_SUBSTRATE_STORE_URL set (config.py:73-106).',
        'The pipeline cache is bypassed (refresh=true or V2_PIPELINE_CACHE_ENABLED=false): a cache hit writes nothing to the store.',
        'Oxigraph answers: exit 1 otherwise (scripts/v2/unify.py:69-71).',
        'The ontology is prepared, so the canonical shapes exist.'
      ],
      outcome: 'urn:pulse:graph:canonical is replaced only if it conforms (exit 3 and the previous graph kept otherwise); contested selections are annotated in urn:pulse:graph:prov; /v2/graph/entity answers from it.',
      steps: [
        { from: 'client', to: 'extract-post', label: 'POST /v2/extract refresh=true', writes: ['api-extract-request.refresh'] },
        { from: 'extract-post', to: 'run-extract-job', label: 'asyncio.create_task()' },
        { from: 'run-extract-job', to: 'execute-extraction', label: 'execute_extraction()' },
        { from: 'execute-extraction', to: 'execute', label: '_execute()' },
        { from: 'execute', to: 'run-pipeline', label: 'run_pipeline(PAYLOAD_CHAIN)' },
        { from: 'run-pipeline', to: 'payload-chain', label: 'PAYLOAD_CHAIN' },
        { from: 'payload-chain', to: 'substrate-proj', label: 'build_substrate(): one graph per platform', writes: ['g-output', 'pulse-extraction-output', 'pulse-source-snapshot'] },
        { from: 'substrate-proj', to: 'mapping-engine', label: 'raw YAML mappings' },
        { from: 'payload-chain', to: 'canonical-proj', label: 'project_canonical()' },
        { from: 'payload-chain', to: 'extraction-run', label: 'build_extraction_run()', writes: ['pulse-extraction-run'] },
        { from: 'payload-chain', to: 'substrate-write', label: '_write_substrate()', writes: ['g-meta', 'g-evidence'] },
        { from: 'substrate-write', to: 'layers', label: 'validate_substrate(): per slice, report only' },
        { from: 'layers', to: 'shape-loaders', label: 'load raw shapes' },
        { from: 'substrate-write', to: 'oxigraph-store', label: 'load_nquads()' },
        { from: 'oxigraph-store', to: 'oxigraph', label: 'POST /store (N-Quads, no ?graph=)', writes: ['g-output', 'g-meta', 'g-evidence'] },
        { from: 'developer', to: 'unify-script', label: 'python scripts/v2/unify.py <store>' },
        { from: 'unify-script', to: 'unify-store', label: 'unify_store()' },
        { from: 'unify-store', to: 'read-substrate', label: 'read_substrate()' },
        { from: 'read-substrate', to: 'oxigraph', label: 'SELECT … STRSTARTS(?g, "urn:pulse:output:")', reads: ['g-output'] },
        { from: 'unify-store', to: 'identity-merge', label: 'cluster_records() · merge_cluster()' },
        { from: 'identity-merge', to: 'merge-policy', label: 'disposition(property)' },
        { from: 'merge-policy', to: 'merge-yaml', label: 'load_policy("policies.merge")' },
        { from: 'unify-store', to: 'write-canonical', label: 'write_canonical()' },
        { from: 'write-canonical', to: 'ontology', label: 'enforce_canonical(): canonical shapes' },
        { from: 'write-canonical', to: 'oxigraph', label: 'DROP GRAPH canonical · POST /store', writes: ['g-canonical'] },
        { from: 'unify-store', to: 'prov-writer', label: 'write_provenance()' },
        { from: 'prov-writer', to: 'oxigraph', label: 'SELECT history · DELETE · INSERT DATA', reads: ['g-prov'], writes: ['g-prov'] },
        { from: 'unify-script', to: 'developer', label: 'exit 0 (3 = canonical refused)', reply: true },
        { from: 'client', to: 'graph-api', label: 'GET /v2/graph/entity?iri=…' },
        { from: 'graph-api', to: 'iri-term', label: 'iri_term(): bad IRI is a 400' },
        { from: 'graph-api', to: 'oxigraph-store', label: 'select()' },
        { from: 'oxigraph-store', to: 'oxigraph', label: 'POST /query GRAPH canonical', reads: ['g-canonical'] },
        { from: 'graph-api', to: 'client', label: '200 JSON-LD node', reply: true }
      ] },

    { id: 'ontology-debug', name: 'Debugging a new ontology version', icon: 'tabler:bug',
      desc: 'What a developer runs when the pinned Open Pulse Ontology moves, from re-pinning the release to seeing SHACL warnings on a live extraction.',
      actor: 'developer',
      goal: 'Move to a new ontology release and find what breaks before it reaches /v2/extract output.',
      trigger: 'A new upstream open-pulse-ontology release to pin: prepare_ontology.py --pin <version> rewrites config/ontology.lock.json.',
      preconditions: [
        'The lock names the new release and its checksums: prepare_ontology.py reads the pin from config/ontology.lock.json (prepare_ontology.py:83-97).',
        'Patches that landed upstream are deleted in the same commit (ontology/patches/README.md).'
      ],
      outcome: 'Generated models and @context are in sync (just ontology-models-check passes), the mapping check validates, tests pass, conformance matches the baselines, and the service is restarted so it reloads the cached shapes.',
      steps: [
        { from: 'developer', to: 'prepare-ontology', label: 'just ontology-prepare' },
        { from: 'prepare-ontology', to: 'ontology-upstream', label: 'GET release assets · verify SHA-256' },
        { from: 'prepare-ontology', to: 'ontology', label: 'rewrite files · git apply patches/*' },
        { from: 'developer', to: 'generate-models', label: 'just ontology-models-generate' },
        { from: 'generate-models', to: 'ontology', label: 'read_shapes() · read_enumerations()', reads: ['person', 'software-source-code', 'org-organization'] },
        { from: 'generate-models', to: 'generated', label: 'write context.jsonld, raw/canonical.py' },
        { from: 'developer', to: 'mapping-check', label: 'python -m …mapping --check' },
        { from: 'mapping-check', to: 'mapping-engine', label: 'mapping_manifest()' },
        { from: 'mapping-engine', to: 'mapping-config', label: 'parse mappings + policies' },
        { from: 'mapping-engine', to: 'generated', label: 'targets vs generated models' },
        { from: 'mapping-check', to: 'developer', label: 'Validated N mappings… or a traceback', reply: true },
        { from: 'developer', to: 'ontology-tests', label: 'just test' },
        { from: 'ontology-tests', to: 'ontology', label: 'shape caps, ten canonical shapes' },
        { from: 'ontology-tests', to: 'merge-yaml', label: 'every uncapped property classified' },
        { from: 'developer', to: 'conformance', label: 'canonical_conformance.py <corpus> --layer …' },
        { from: 'conformance', to: 'canonical-proj', label: 'project_canonical() per record', writes: ['software-source-code', 'person'] },
        { from: 'conformance', to: 'ontology', label: 'SHACL against the layer shapes' },
        { from: 'conformance', to: 'developer', label: 'N/N conformant + violations (exit 0)', reply: true },
        { from: 'developer', to: 'extract-post', label: 'POST /v2/extract include_run_report=true', writes: ['api-extract-request.include_run_report'] },
        { from: 'extract-post', to: 'run-extract-job', label: 'asyncio.create_task()' },
        { from: 'run-extract-job', to: 'execute-extraction', label: 'execute_extraction()' },
        { from: 'execute-extraction', to: 'execute', label: '_execute()' },
        { from: 'execute', to: 'run-pipeline', label: 'run_pipeline(PAYLOAD_CHAIN)' },
        { from: 'run-pipeline', to: 'payload-chain', label: 'PAYLOAD_CHAIN' },
        { from: 'payload-chain', to: 'shacl-gate', label: '_shacl_gate()' },
        { from: 'shacl-gate', to: 'shape-loaders', label: 'canonical shapes (restart to reload)' },
        { from: 'shacl-gate', to: 'shacl-validator', label: 'validate_graph()' },
        { from: 'developer', to: 'extract-job', label: 'GET /v2/jobs/{job_id}' },
        { from: 'extract-job', to: 'developer', label: 'warnings "SHACL violation: …" + run_report', reply: true, reads: ['api-extract-response.warnings', 'api-extract-response.run_report'] },
        { from: 'developer', to: 'explain-ontology', label: 'just explain-ontology' },
        { from: 'explain-ontology', to: 'ontology', label: 'shapes, enumerations, definitions' },
        { from: 'explain-ontology', to: 'merge-yaml', label: 'merge dispositions' }
      ] }
  ],

  defaultPins: ['client', 'extract-post', 'orchestrator', 'chains', 'canonical-proj', 'cache', 'sources', 'oxigraph', 'unify-cli', 'github'],

  // ── Data layer: canonical/run shapes imported with import-schema.mjs from the pinned TTL,
  // strict schemas from schema/json/strict/, the rest written from the code. ────
  schemas: [
    {
      "id": "canonical",
      "name": "Canonical shapes (v3)",
      "kind": "ontology",
      "format": "shacl",
      "in": "contracts",
      "namespace": "https://open-pulse.epfl.ch/ontology#",
      "path": "vendor/open-pulse-ontology/src/ontology/ontology-shapes-canonical.ttl",
      "tech": [
        "SHACL",
        "OWL"
      ],
      "desc": "The closed shapes /v2/extract returns and graph:canonical holds. Identity lives in platform profiles; identifiers are bare (pulse:ror stays a URL).",
      "notes": [
        "Project shape omitted: GME emits no projects."
      ]
    },
    {
      "id": "run-shapes",
      "name": "Run description shapes",
      "kind": "ontology",
      "format": "shacl",
      "in": "stage-impl",
      "namespace": "https://open-pulse.epfl.ch/ontology#",
      "path": "vendor/open-pulse-ontology/src/ontology/ontology-shapes-provenance.ttl",
      "tech": [
        "SHACL",
        "PROV-O"
      ],
      "desc": "How a run describes itself: ExtractionRun and SoftwareAgent (provenance shapes), one ExtractionOutput per platform and its SourceSnapshot (raw shapes). Returned as extraction_run and stored in the meta graph."
    },
    {
      "id": "graphs",
      "name": "Oxigraph named graphs",
      "kind": "document",
      "in": "oxigraph",
      "tech": [
        "RDF 1.1 datasets",
        "RDF-star"
      ],
      "path": "git_metadata_extractor/store/oxigraph.py",
      "desc": "The store layout: per-run substrate graphs (append-only), the canonical graph (replaced each unifier pass) and the provenance graph (upserted)."
    },
    {
      "id": "sqlite",
      "name": "Provider cache (SQLite)",
      "kind": "relational",
      "format": "sql",
      "in": "cache",
      "path": "git_metadata_extractor/providers/cache.py",
      "line": 45,
      "tech": [
        "SQLite"
      ],
      "desc": "Schema applied with executescript after PRAGMA journal_mode=WAL."
    },
    {
      "id": "api-payloads",
      "name": "/v2 payloads",
      "kind": "api",
      "in": "http-api",
      "path": "git_metadata_extractor/api_models/contracts.py",
      "tech": [
        "Pydantic",
        "OpenAPI"
      ],
      "desc": "Request, job and response models of the extraction API; the OpenAPI document is served at /openapi.json."
    },
    {
      "id": "strict",
      "name": "Strict JSON Schemas",
      "kind": "json-schema",
      "format": "json-schema",
      "in": "contracts",
      "path": "git_metadata_extractor/schema/json/strict/",
      "tech": [
        "JSON Schema"
      ],
      "desc": "The v2-shaped intermediate the agents and stages work on, checked per entity by strict_validation before projection. Regenerate models with just v2-models-generate after an edit."
    }
  ],
  entities: [
    {
      "id": "person",
      "schema": "canonical",
      "name": "schema:Person",
      "iri": "http://schema.org/Person",
      "path": "vendor/open-pulse-ontology/src/ontology/ontology-shapes-canonical.ttl",
      "line": 177,
      "fields": [
        {
          "name": "schema:name",
          "type": "xsd:string",
          "required": true,
          "many": true,
          "iri": "http://schema.org/name",
          "line": 20
        },
        {
          "name": "pulse:orcidIdentifier",
          "type": "xsd:string",
          "many": true,
          "iri": "https://open-pulse.epfl.ch/ontology#orcidIdentifier",
          "desc": "ORCID identifier validation.",
          "line": 135
        },
        {
          "name": "pulse:hasProfile",
          "type": "pulse:PlatformProfile",
          "many": true,
          "ref": "pulse-platform-profile",
          "iri": "https://open-pulse.epfl.ch/ontology#hasProfile",
          "desc": "Platform-scoped identities (GitHub, Infoscience, ...) held by this person. Each carries the name/email/handle used on that platform.",
          "line": 185
        },
        {
          "name": "pulse:hasContribution",
          "type": "pulse:Contribution",
          "many": true,
          "ref": "pulse-contribution",
          "iri": "https://open-pulse.epfl.ch/ontology#hasContribution",
          "desc": "Has Contribution",
          "line": 190
        },
        {
          "name": "org:hasMembership",
          "type": "org:Membership",
          "many": true,
          "ref": "org-membership",
          "iri": "http://www.w3.org/ns/org#hasMembership",
          "desc": "hasMembership",
          "line": 192
        },
        {
          "name": "pulse:owns",
          "type": "SoftwareSourceCode",
          "many": true,
          "ref": "software-source-code",
          "iri": "https://open-pulse.epfl.ch/ontology#owns",
          "desc": "Owns Repository",
          "line": 197
        },
        {
          "name": "pulse:hasAuthoredArticle",
          "type": "ScholarlyArticle",
          "many": true,
          "ref": "scholarly-article",
          "iri": "https://open-pulse.epfl.ch/ontology#hasAuthoredArticle",
          "desc": "Scholarly articles authored by this person.",
          "line": 202
        }
      ],
      "notes": [
        "Closed shape: no other properties."
      ],
      "desc": "Closed shape. schema:name is required, and either pulse:orcidIdentifier or pulse:hasProfile (sh:or). @id: the ORCID iD, else the GitHub profile URL, else urn:pulse:{uuid}.",
      "code": "canonical-proj"
    },
    {
      "id": "pulse-platform-profile",
      "schema": "canonical",
      "name": "pulse:PlatformProfile",
      "iri": "https://open-pulse.epfl.ch/ontology#PlatformProfile",
      "path": "vendor/open-pulse-ontology/src/ontology/ontology-shapes-canonical.ttl",
      "line": 213,
      "fields": [
        {
          "name": "pulse:platform",
          "type": "pulse:PlatformEnumeration",
          "required": true,
          "iri": "https://open-pulse.epfl.ch/ontology#platform",
          "desc": "Which platform this profile lives on (from the Platform enumeration).",
          "line": 219
        },
        {
          "name": "pulse:profileOf",
          "type": "Person",
          "ref": "person",
          "iri": "https://open-pulse.epfl.ch/ontology#profileOf",
          "desc": "Optional back-link to the person this profile belongs to.",
          "line": 227
        },
        {
          "name": "schema:name",
          "type": "xsd:string",
          "many": true,
          "iri": "http://schema.org/name",
          "desc": "The name as it appears on this platform (may differ per platform).",
          "line": 234
        },
        {
          "name": "schema:email",
          "type": "Literal",
          "many": true,
          "iri": "http://schema.org/email",
          "desc": "Platform email pattern allowing '+' sub-addressing (e.g. GitHub '1024+user@users.noreply.github.com').",
          "line": 47
        },
        {
          "name": "schema:url",
          "type": "IRI",
          "many": true,
          "iri": "http://schema.org/url",
          "desc": "Standard validation for any web URL.",
          "line": 41
        },
        {
          "name": "pulse:platformUsername",
          "type": "xsd:string",
          "many": true,
          "iri": "https://open-pulse.epfl.ch/ontology#platformUsername",
          "desc": "The person's handle on this platform (e.g. a GitHub login, Hugging Face username, or Infoscience person identifier), interpreted relative to pulse:platform.",
          "line": 61
        },
        {
          "name": "pulse:platformInternalId",
          "type": "xsd:string",
          "iri": "https://open-pulse.epfl.ch/ontology#platformInternalId",
          "desc": "The stable platform-issued internal ID, interpreted relative to pulse:platform.",
          "line": 67
        },
        {
          "name": "pulse:platformInstance",
          "type": "IRI",
          "iri": "https://open-pulse.epfl.ch/ontology#platformInstance",
          "desc": "Base URI of the self-hosted platform deployment this profile lives on; absent means the platform's canonical public instance.",
          "line": 74
        },
        {
          "name": "pulse:platformNodeId",
          "type": "xsd:string",
          "iri": "https://open-pulse.epfl.ch/ontology#platformNodeId",
          "desc": "A platform's own opaque global node ID, interpreted relative to pulse:platform.",
          "line": 81
        }
      ],
      "notes": [
        "Closed shape: no other properties."
      ],
      "desc": "One identity on one platform (GitHub, ORCID, Infoscience…): pulse:platform is required, plus a username, an email or a URL. Lets one person keep several identities without collapsing them.",
      "code": "canonical-proj"
    },
    {
      "id": "pulse-organization-profile",
      "schema": "canonical",
      "name": "pulse:OrganizationProfile",
      "iri": "https://open-pulse.epfl.ch/ontology#OrganizationProfile",
      "path": "vendor/open-pulse-ontology/src/ontology/ontology-shapes-canonical.ttl",
      "line": 251,
      "fields": [
        {
          "name": "pulse:platform",
          "type": "pulse:PlatformEnumeration",
          "required": true,
          "iri": "https://open-pulse.epfl.ch/ontology#platform",
          "desc": "Which platform this profile lives on (from the Platform enumeration).",
          "line": 257
        },
        {
          "name": "pulse:organizationProfileOf",
          "type": "org:Organization",
          "ref": "org-organization",
          "iri": "https://open-pulse.epfl.ch/ontology#organizationProfileOf",
          "desc": "Optional back-link to the organization this profile belongs to.",
          "line": 265
        },
        {
          "name": "pulse:organizationHandle",
          "type": "xsd:string",
          "required": true,
          "iri": "https://open-pulse.epfl.ch/ontology#organizationHandle",
          "desc": "The org's handle on this platform (e.g. a GitHub login, a Hugging Face org slug, or an Infoscience organization UUID).",
          "line": 272
        },
        {
          "name": "schema:name",
          "type": "xsd:string",
          "many": true,
          "iri": "http://schema.org/name",
          "desc": "The name as it appears on this platform (may differ per platform).",
          "line": 280
        },
        {
          "name": "schema:url",
          "type": "IRI",
          "many": true,
          "iri": "http://schema.org/url",
          "desc": "Standard validation for any web URL.",
          "line": 41
        },
        {
          "name": "pulse:platformInternalId",
          "type": "xsd:string",
          "iri": "https://open-pulse.epfl.ch/ontology#platformInternalId",
          "desc": "The stable platform-issued internal ID, interpreted relative to pulse:platform.",
          "line": 67
        },
        {
          "name": "pulse:platformInstance",
          "type": "IRI",
          "iri": "https://open-pulse.epfl.ch/ontology#platformInstance",
          "desc": "Base URI of the self-hosted platform deployment this profile lives on; absent means the platform's canonical public instance.",
          "line": 74
        }
      ],
      "notes": [
        "Closed shape: no other properties."
      ],
      "desc": "An organization identity on one platform: pulse:platform and pulse:organizationHandle are required.",
      "code": "canonical-proj"
    },
    {
      "id": "scholarly-article",
      "schema": "canonical",
      "name": "schema:ScholarlyArticle",
      "iri": "http://schema.org/ScholarlyArticle",
      "path": "vendor/open-pulse-ontology/src/ontology/ontology-shapes-canonical.ttl",
      "line": 289,
      "fields": [
        {
          "name": "schema:name",
          "type": "xsd:string",
          "required": true,
          "many": true,
          "iri": "http://schema.org/name",
          "line": 20
        },
        {
          "name": "pulse:doi",
          "type": "xsd:string",
          "required": true,
          "many": true,
          "iri": "https://open-pulse.epfl.ch/ontology#doi",
          "desc": "Standard DOI validation.",
          "line": 127
        },
        {
          "name": "schema:author",
          "type": "Person",
          "required": true,
          "many": true,
          "ref": "person",
          "iri": "http://schema.org/author",
          "desc": "The author of this article",
          "line": 296
        },
        {
          "name": "schema:sourceOrganization",
          "type": "org:Organization",
          "many": true,
          "ref": "org-organization",
          "iri": "http://schema.org/sourceOrganization",
          "desc": "Source Organization",
          "line": 297
        },
        {
          "name": "pulse:hasDeposit",
          "type": "pulse:Deposit",
          "required": true,
          "many": true,
          "ref": "pulse-deposit",
          "iri": "https://open-pulse.epfl.ch/ontology#hasDeposit",
          "desc": "Platform-specific deposits of this article (e.g. its Zenodo record, its Infoscience entry, its arXiv submission). Each carries that platform's own internal ID, access right, publisher and publication date.",
          "line": 299
        }
      ],
      "notes": [
        "Closed shape: no other properties."
      ],
      "desc": "schema:name, a bare pulse:doi, schema:author and pulse:hasDeposit are required; the publication date lives on the deposit. @id: https://doi.org/{doi}.",
      "code": "canonical-proj"
    },
    {
      "id": "pulse-deposit",
      "schema": "canonical",
      "name": "pulse:Deposit",
      "iri": "https://open-pulse.epfl.ch/ontology#Deposit",
      "path": "vendor/open-pulse-ontology/src/ontology/ontology-shapes-canonical.ttl",
      "line": 306,
      "fields": [
        {
          "name": "pulse:platform",
          "type": "pulse:PlatformEnumeration",
          "required": true,
          "iri": "https://open-pulse.epfl.ch/ontology#platform",
          "desc": "Which platform this deposit lives on (e.g. pulse:Zenodo, pulse:Infoscience, pulse:ArXiv).",
          "line": 312
        },
        {
          "name": "pulse:depositOf",
          "type": "ScholarlyArticle",
          "ref": "scholarly-article",
          "iri": "https://open-pulse.epfl.ch/ontology#depositOf",
          "desc": "Back-link to the article this is a deposit of.",
          "line": 320
        },
        {
          "name": "pulse:platformInternalId",
          "type": "xsd:string",
          "iri": "https://open-pulse.epfl.ch/ontology#platformInternalId",
          "desc": "The stable platform-issued internal ID, interpreted relative to pulse:platform.",
          "line": 67
        },
        {
          "name": "schema:datePublished",
          "type": "xsd:date",
          "required": true,
          "iri": "http://schema.org/datePublished",
          "desc": "The date this deposit was published/registered on its platform.",
          "line": 328
        },
        {
          "name": "schema:publisher",
          "type": "xsd:string",
          "iri": "http://schema.org/publisher",
          "desc": "The publisher's name, as free text.",
          "line": 336
        },
        {
          "name": "pulse:publicationType",
          "type": "pulse:PublicationTypeEnumeration",
          "many": true,
          "iri": "https://open-pulse.epfl.ch/ontology#publicationType",
          "desc": "Must be a valid IRI from the Publication Type enumeration (e.g., pulse:JournalArticle).",
          "line": 111
        },
        {
          "name": "pulse:accessRight",
          "type": "pulse:AccessRightEnumeration",
          "iri": "https://open-pulse.epfl.ch/ontology#accessRight",
          "desc": "Must be a valid IRI from the Access Right enumeration (e.g., pulse:OpenAccess).",
          "line": 118
        }
      ],
      "notes": [
        "Closed shape: no other properties."
      ],
      "desc": "Where an article is deposited: pulse:platform and schema:datePublished (xsd:date) are required.",
      "code": "canonical-proj"
    },
    {
      "id": "org-organization",
      "schema": "canonical",
      "name": "org:Organization",
      "iri": "http://www.w3.org/ns/org#Organization",
      "path": "vendor/open-pulse-ontology/src/ontology/ontology-shapes-canonical.ttl",
      "line": 345,
      "fields": [
        {
          "name": "schema:name",
          "type": "xsd:string",
          "required": true,
          "many": true,
          "iri": "http://schema.org/name",
          "line": 20
        },
        {
          "name": "pulse:ror",
          "type": "xsd:string",
          "many": true,
          "iri": "https://open-pulse.epfl.ch/ontology#ror",
          "desc": "Standard ROR ID validation.",
          "line": 142
        },
        {
          "name": "pulse:organizationType",
          "type": "pulse:OrganizationTypeEnumeration",
          "many": true,
          "iri": "https://open-pulse.epfl.ch/ontology#organizationType",
          "desc": "Must be a valid IRI from the Organization Type enumeration (e.g., pulse:University).",
          "line": 54
        },
        {
          "name": "org:hasUnit",
          "type": "org:Organization",
          "many": true,
          "ref": "org-organization",
          "iri": "http://www.w3.org/ns/org#hasUnit",
          "desc": "Link to a subunit, project, or department.",
          "line": 149
        },
        {
          "name": "org:unitOf",
          "type": "org:Organization",
          "many": true,
          "ref": "org-organization",
          "iri": "http://www.w3.org/ns/org#unitOf",
          "desc": "Link back to the managing/parent organization.",
          "line": 155
        },
        {
          "name": "pulse:hasOrganizationProfile",
          "type": "pulse:OrganizationProfile",
          "many": true,
          "ref": "pulse-organization-profile",
          "iri": "https://open-pulse.epfl.ch/ontology#hasOrganizationProfile",
          "desc": "Platform-scoped identities (GitHub, Hugging Face, Infoscience, ...) held by this organization. Each carries the handle/name/url used on that platform.",
          "line": 356
        },
        {
          "name": "pulse:owns",
          "type": "SoftwareSourceCode",
          "many": true,
          "ref": "software-source-code",
          "iri": "https://open-pulse.epfl.ch/ontology#owns",
          "desc": "Repositories owned by this organization.",
          "line": 362
        }
      ],
      "notes": [
        "Closed shape: no other properties."
      ],
      "desc": "Closed shape, ignores schema:identifier. schema:name is required, and either pulse:ror or pulse:hasOrganizationProfile. @id: the ROR URL, else the GitHub profile URL, else urn:pulse:{uuid}.",
      "code": "canonical-proj"
    },
    {
      "id": "software-source-code",
      "schema": "canonical",
      "name": "schema:SoftwareSourceCode",
      "iri": "http://schema.org/SoftwareSourceCode",
      "path": "vendor/open-pulse-ontology/src/ontology/ontology-shapes-canonical.ttl",
      "line": 373,
      "fields": [
        {
          "name": "schema:name",
          "type": "xsd:string",
          "required": true,
          "many": true,
          "iri": "http://schema.org/name",
          "line": 20
        },
        {
          "name": "pulse:repositoryType",
          "type": "pulse:RepositoryTypeEnumeration",
          "many": true,
          "iri": "https://open-pulse.epfl.ch/ontology#repositoryType",
          "desc": "Must be a valid IRI from the Repository Type enumeration (e.g., pulse:Software).",
          "line": 104
        },
        {
          "name": "pulse:discipline",
          "type": "pulse:DisciplineEnumeration",
          "many": true,
          "iri": "https://open-pulse.epfl.ch/ontology#discipline",
          "desc": "Must be a valid IRI from the Wikidata-based Discipline enumeration.",
          "line": 97
        },
        {
          "name": "pulse:platformInternalId",
          "type": "xsd:string",
          "iri": "https://open-pulse.epfl.ch/ontology#platformInternalId",
          "desc": "The stable platform-issued internal ID, interpreted relative to pulse:platform.",
          "line": 67
        },
        {
          "name": "pulse:platformNodeId",
          "type": "xsd:string",
          "iri": "https://open-pulse.epfl.ch/ontology#platformNodeId",
          "desc": "A platform's own opaque global node ID, interpreted relative to pulse:platform.",
          "line": 81
        },
        {
          "name": "schema:author",
          "type": "Person",
          "required": true,
          "many": true,
          "ref": "person",
          "iri": "http://schema.org/author",
          "desc": "The author of this repository.",
          "line": 383
        },
        {
          "name": "pulse:platform",
          "type": "pulse:PlatformEnumeration",
          "required": true,
          "iri": "https://open-pulse.epfl.ch/ontology#platform",
          "desc": "The code-hosting platform this repository lives on (e.g. pulse:GitHub, pulse:GitLab, pulse:Bitbucket).",
          "line": 385
        },
        {
          "name": "pulse:repositoryStars",
          "type": "xsd:integer",
          "iri": "https://open-pulse.epfl.ch/ontology#repositoryStars",
          "desc": "Number of stars for the repository.",
          "line": 161
        },
        {
          "name": "pulse:repositoryForks",
          "type": "xsd:integer",
          "iri": "https://open-pulse.epfl.ch/ontology#repositoryForks",
          "desc": "Number of forks for the repository.",
          "line": 168
        },
        {
          "name": "schema:dateCreated",
          "type": "xsd:dateTime",
          "many": true,
          "iri": "http://schema.org/dateCreated",
          "desc": "Creation Date",
          "line": 394
        },
        {
          "name": "pulse:repositoryHandle",
          "type": "xsd:string",
          "required": true,
          "iri": "https://open-pulse.epfl.ch/ontology#repositoryHandle",
          "desc": "The repository handle, e.g. 'owner/repository' (GitHub, Bitbucket) or 'group/subgroup/project' (GitLab's nested groups).",
          "line": 88
        },
        {
          "name": "schema:license",
          "type": "IRI",
          "many": true,
          "iri": "http://schema.org/license",
          "desc": "License",
          "line": 396
        },
        {
          "name": "schema:citation",
          "type": "IRI",
          "many": true,
          "iri": "http://schema.org/citation",
          "desc": "Citation",
          "line": 397
        },
        {
          "name": "schema:programmingLanguage",
          "type": "xsd:string",
          "many": true,
          "iri": "http://schema.org/programmingLanguage",
          "line": 398
        },
        {
          "name": "pulse:ownedBy",
          "iri": "https://open-pulse.epfl.ch/ontology#ownedBy",
          "desc": "The Person or Organization that owns this repository.",
          "line": 400
        },
        {
          "name": "pulse:isForkOf",
          "type": "SoftwareSourceCode",
          "ref": "software-source-code",
          "iri": "https://open-pulse.epfl.ch/ontology#isForkOf",
          "desc": "The repository this was forked from.",
          "line": 410
        }
      ],
      "notes": [
        "Closed shape: no other properties."
      ],
      "desc": "The repository: schema:name, schema:author, pulse:platform and pulse:repositoryHandle (owner/name) are required. @id: https://github.com/{owner}/{name}. Stars and forks come from GitHub REST.",
      "code": "canonical-proj"
    },
    {
      "id": "pulse-contribution",
      "schema": "canonical",
      "name": "pulse:Contribution",
      "iri": "https://open-pulse.epfl.ch/ontology#Contribution",
      "path": "vendor/open-pulse-ontology/src/ontology/ontology-shapes-canonical.ttl",
      "line": 417,
      "fields": [
        {
          "name": "pulse:contributionTo",
          "type": "SoftwareSourceCode",
          "required": true,
          "ref": "software-source-code",
          "iri": "https://open-pulse.epfl.ch/ontology#contributionTo",
          "desc": "The repository this contribution belongs to.",
          "line": 423
        },
        {
          "name": "pulse:contributionCount",
          "type": "xsd:integer",
          "required": true,
          "many": true,
          "iri": "https://open-pulse.epfl.ch/ontology#contributionCount",
          "desc": "Number of commits made.",
          "line": 431
        },
        {
          "name": "pulse:firstContributionDate",
          "type": "xsd:dateTime",
          "many": true,
          "iri": "https://open-pulse.epfl.ch/ontology#firstContributionDate",
          "desc": "First Contribution Date",
          "line": 438
        },
        {
          "name": "pulse:lastContributionDate",
          "type": "xsd:dateTime",
          "many": true,
          "iri": "https://open-pulse.epfl.ch/ontology#lastContributionDate",
          "desc": "Last Contribution Date",
          "line": 443
        },
        {
          "name": "schema:author",
          "type": "Person",
          "required": true,
          "ref": "person",
          "iri": "http://schema.org/author",
          "desc": "The person who made these contributions.",
          "line": 448
        },
        {
          "name": "pulse:gitAuthorName",
          "type": "xsd:string",
          "iri": "https://open-pulse.epfl.ch/ontology#gitAuthorName",
          "desc": "The author name as it literally appeared in the aggregated commits.",
          "line": 456
        },
        {
          "name": "pulse:gitAuthorEmail",
          "type": "xsd:string",
          "iri": "https://open-pulse.epfl.ch/ontology#gitAuthorEmail",
          "desc": "The author email as it literally appeared in the aggregated commits.",
          "line": 463
        }
      ],
      "notes": [
        "Closed shape: no other properties."
      ],
      "desc": "A person on a repository: pulse:contributionTo, pulse:contributionCount (GitHub running total, merged with MAX) and one schema:author are required. @id: {person}__{repo}.",
      "code": "canonical-proj"
    },
    {
      "id": "org-membership",
      "schema": "canonical",
      "name": "org:Membership",
      "iri": "http://www.w3.org/ns/org#Membership",
      "path": "vendor/open-pulse-ontology/src/ontology/ontology-shapes-canonical.ttl",
      "line": 470,
      "fields": [
        {
          "name": "org:organization",
          "type": "org:Organization",
          "required": true,
          "ref": "org-organization",
          "iri": "http://www.w3.org/ns/org#organization",
          "desc": "Organization",
          "line": 476
        },
        {
          "name": "org:role",
          "type": "xsd:string",
          "iri": "http://www.w3.org/ns/org#role",
          "desc": "Role",
          "line": 483
        },
        {
          "name": "time:hasBeginning",
          "type": "xsd:date",
          "many": true,
          "iri": "http://www.w3.org/2006/time#hasBeginning",
          "desc": "Start Date",
          "line": 485
        },
        {
          "name": "time:hasEnd",
          "type": "xsd:date",
          "iri": "http://www.w3.org/2006/time#hasEnd",
          "desc": "End Date",
          "line": 490
        }
      ],
      "notes": [
        "Closed shape: no other properties."
      ],
      "desc": "A person in an organization: org:organization is required; the agents keep time:hasBeginning <= time:hasEnd. @id: {person}__{org}.",
      "code": "canonical-proj"
    },
    {
      "id": "pulse-extraction-run",
      "schema": "run-shapes",
      "name": "pulse:ExtractionRun",
      "iri": "https://open-pulse.epfl.ch/ontology#ExtractionRun",
      "path": "vendor/open-pulse-ontology/src/ontology/ontology-shapes-provenance.ttl",
      "line": 23,
      "fields": [
        {
          "name": "prov:used",
          "type": "pulse:SourceSnapshot",
          "many": true,
          "iri": "http://www.w3.org/ns/prov#used",
          "desc": "Used Snapshot",
          "line": 29
        },
        {
          "name": "prov:startedAtTime",
          "type": "xsd:dateTime",
          "iri": "http://www.w3.org/ns/prov#startedAtTime",
          "desc": "Started At",
          "line": 35
        },
        {
          "name": "prov:endedAtTime",
          "type": "xsd:dateTime",
          "iri": "http://www.w3.org/ns/prov#endedAtTime",
          "desc": "Ended At",
          "line": 41
        },
        {
          "name": "pulse:extractionSeed",
          "type": "xsd:string",
          "many": true,
          "iri": "https://open-pulse.epfl.ch/ontology#extractionSeed",
          "desc": "Extraction Seed",
          "line": 47
        },
        {
          "name": "pulse:extractedBy",
          "type": "prov:SoftwareAgent",
          "ref": "prov-software-agent",
          "iri": "https://open-pulse.epfl.ch/ontology#extractedBy",
          "desc": "Extracted By",
          "line": 52
        }
      ],
      "notes": [
        "Closed shape: no other properties."
      ],
      "desc": "One pipeline run: prov:used snapshots (ontology patch 10), start and end times, seed, extractedBy. IRI urn:pulse:run:<run>.",
      "code": "extraction-run"
    },
    {
      "id": "prov-software-agent",
      "schema": "run-shapes",
      "name": "prov:SoftwareAgent",
      "iri": "http://www.w3.org/ns/prov#SoftwareAgent",
      "path": "vendor/open-pulse-ontology/src/ontology/ontology-shapes-provenance.ttl",
      "line": 58,
      "fields": [
        {
          "name": "schema:name",
          "type": "xsd:string",
          "iri": "http://schema.org/name",
          "desc": "Name",
          "line": 64
        },
        {
          "name": "schema:softwareVersion",
          "type": "xsd:string",
          "iri": "http://schema.org/softwareVersion",
          "desc": "Version",
          "line": 70
        }
      ],
      "notes": [
        "Closed shape: no other properties."
      ],
      "desc": "The extractor itself, urn:pulse:agent:git-metadata-extractor.",
      "code": "extraction-run"
    },
    {
      "id": "pulse-extraction-output",
      "schema": "run-shapes",
      "name": "pulse:ExtractionOutput",
      "iri": "https://open-pulse.epfl.ch/ontology#ExtractionOutput",
      "path": "vendor/open-pulse-ontology/src/ontology/ontology-shapes-raw.ttl",
      "line": 467,
      "fields": [
        {
          "name": "prov:wasGeneratedBy",
          "type": "pulse:ExtractionRun",
          "iri": "http://www.w3.org/ns/prov#wasGeneratedBy",
          "desc": "Was Generated By",
          "line": 473,
          "ref": "pulse-extraction-run"
        },
        {
          "name": "pulse:platform",
          "type": "pulse:PlatformEnumeration",
          "iri": "https://open-pulse.epfl.ch/ontology#platform",
          "desc": "Platform",
          "line": 479
        },
        {
          "name": "prov:generatedAtTime",
          "type": "xsd:dateTime",
          "iri": "http://www.w3.org/ns/prov#generatedAtTime",
          "desc": "Generated At",
          "line": 485
        },
        {
          "name": "prov:used",
          "type": "pulse:SourceSnapshot",
          "ref": "pulse-source-snapshot",
          "iri": "http://www.w3.org/ns/prov#used",
          "desc": "Used",
          "line": 491
        }
      ],
      "notes": [
        "Closed shape: no other properties."
      ],
      "desc": "One platform slice of one run: prov:wasGeneratedBy the run, pulse:platform, prov:used its SourceSnapshot. Its IRI is also the name of the slice graph.",
      "code": "substrate-proj"
    },
    {
      "id": "pulse-source-snapshot",
      "schema": "run-shapes",
      "name": "pulse:SourceSnapshot",
      "iri": "https://open-pulse.epfl.ch/ontology#SourceSnapshot",
      "path": "vendor/open-pulse-ontology/src/ontology/ontology-shapes-raw.ttl",
      "line": 503,
      "fields": [
        {
          "name": "schema:additionalProperty",
          "type": "PropertyValue",
          "many": true,
          "iri": "http://schema.org/additionalProperty",
          "desc": "Snapshot Metadata",
          "line": 509
        },
        {
          "name": "prov:wasDerivedFrom",
          "type": "prov:Entity",
          "many": true,
          "iri": "http://www.w3.org/ns/prov#wasDerivedFrom",
          "desc": "Derived From",
          "line": 515
        },
        {
          "name": "schema:name",
          "type": "xsd:string",
          "iri": "http://schema.org/name",
          "desc": "Name",
          "line": 521
        },
        {
          "name": "schema:softwareVersion",
          "type": "xsd:string",
          "iri": "http://schema.org/softwareVersion",
          "desc": "Version",
          "line": 527
        },
        {
          "name": "pulse:platform",
          "type": "pulse:PlatformEnumeration",
          "iri": "https://open-pulse.epfl.ch/ontology#platform",
          "desc": "Platform",
          "line": 533
        },
        {
          "name": "prov:generatedAtTime",
          "type": "xsd:dateTime",
          "iri": "http://www.w3.org/ns/prov#generatedAtTime",
          "desc": "Generated At",
          "line": 539
        },
        {
          "name": "schema:url",
          "type": "IRI",
          "iri": "http://schema.org/url",
          "desc": "URL",
          "line": 545
        }
      ],
      "notes": [
        "Closed shape: no other properties."
      ],
      "desc": "Which version of a source the output read: schema:softwareVersion is the remote sources build observed during the run. GitHub gets none, its data is live.",
      "code": "substrate-proj"
    },
    {
      "id": "responses",
      "schema": "sqlite",
      "name": "responses",
      "kind": "table",
      "code": "provider-cache",
      "path": "git_metadata_extractor/providers/cache.py",
      "line": 46,
      "desc": "The only table. Every cache is a namespace of it: pipeline/extract, v2-extract-job/record, agent/<name>, and one per provider.",
      "fields": [
        {
          "name": "key",
          "type": "TEXT",
          "pk": true,
          "line": 47,
          "desc": "sha256 of (namespace, name, params) from ProviderCache.make_key (cache.py:87-93)."
        },
        {
          "name": "value",
          "type": "TEXT (JSON)",
          "required": true,
          "line": 48,
          "desc": "A provider response, an LLM verdict, a V2ExtractResponse or a V2ExtractJob."
        },
        {
          "name": "expires_at",
          "type": "REAL (epoch s)",
          "required": true,
          "line": 49,
          "desc": "Now + V2_PROVIDER_CACHE_TTL_DAYS; expired rows are purged on start."
        }
      ],
      "indexes": [
        {
          "name": "idx_responses_expires",
          "fields": [
            "expires_at"
          ]
        }
      ]
    },
    {
      "id": "api-extract-request",
      "schema": "api-payloads",
      "name": "V2ExtractRequest",
      "code": "extract-post",
      "path": "git_metadata_extractor/api_models/contracts.py",
      "line": 72,
      "desc": "Body of POST /v2/extract (the GET variant takes the same options as query parameters).",
      "fields": [
        {
          "name": "source_mode",
          "type": "string | null",
          "values": [
            "direct",
            "snapshot"
          ],
          "line": 73
        },
        {
          "name": "source_url",
          "type": "string",
          "required": true,
          "line": 80
        },
        {
          "name": "output_format",
          "type": "string",
          "values": [
            "jsonld",
            "json"
          ],
          "default": "jsonld",
          "line": 84
        },
        {
          "name": "agent_runtime",
          "type": "string | null",
          "values": [
            "rule_based",
            "llm",
            "hybrid"
          ],
          "line": 88
        },
        {
          "name": "include_context_summary",
          "type": "boolean",
          "line": 96
        },
        {
          "name": "include_run_report",
          "type": "boolean",
          "line": 100
        },
        {
          "name": "include_internal_fields",
          "type": "boolean",
          "line": 108
        },
        {
          "name": "model_override",
          "type": "V2ModelOverride | null",
          "line": 118
        },
        {
          "name": "refresh",
          "type": "boolean",
          "line": 126,
          "desc": "Skips the pipeline-cache read for this request."
        }
      ]
    },
    {
      "id": "api-job-accepted",
      "schema": "api-payloads",
      "name": "V2ExtractJobAccepted",
      "code": "extract-post",
      "path": "git_metadata_extractor/api_models/contracts.py",
      "line": 214,
      "desc": "The 202 answer to POST /v2/extract.",
      "fields": [
        {
          "name": "job_id",
          "type": "string",
          "pk": true,
          "ref": "api-extract-job.job_id",
          "line": 215
        },
        {
          "name": "status",
          "type": "V2ExtractJobStatus",
          "line": 216
        },
        {
          "name": "status_url",
          "type": "string",
          "line": 217
        },
        {
          "name": "submitted_at",
          "type": "datetime",
          "line": 218
        }
      ]
    },
    {
      "id": "api-extract-job",
      "schema": "api-payloads",
      "name": "V2ExtractJob",
      "code": [
        "job-store",
        "extract-job"
      ],
      "path": "git_metadata_extractor/api_models/contracts.py",
      "line": 198,
      "desc": "The job record: stored in the cache by JobStore and returned by GET /v2/jobs/{job_id}.",
      "fields": [
        {
          "name": "job_id",
          "type": "string",
          "pk": true,
          "line": 199
        },
        {
          "name": "status",
          "type": "V2ExtractJobStatus",
          "required": true,
          "values": [
            "pending",
            "running",
            "completed",
            "failed",
            "cancelled"
          ],
          "states": "job-lifecycle",
          "line": 200
        },
        {
          "name": "request",
          "type": "V2ExtractRequest",
          "required": true,
          "line": 201
        },
        {
          "name": "submitted_at",
          "type": "datetime",
          "required": true,
          "line": 202
        },
        {
          "name": "started_at",
          "type": "datetime | null",
          "line": 203
        },
        {
          "name": "completed_at",
          "type": "datetime | null",
          "line": 204
        },
        {
          "name": "last_heartbeat_at",
          "type": "datetime | null",
          "line": 209
        },
        {
          "name": "result",
          "type": "V2ExtractResponse | null",
          "line": 210
        },
        {
          "name": "error",
          "type": "V2ErrorResponse | null",
          "line": 211
        }
      ]
    },
    {
      "id": "api-extract-response",
      "schema": "api-payloads",
      "name": "V2ExtractResponse",
      "code": "execute",
      "path": "git_metadata_extractor/api_models/contracts.py",
      "line": 137,
      "desc": "The extraction result: the job result, the synchronous GET answer and the pipeline-cache value (without run_report).",
      "fields": [
        {
          "name": "source_mode",
          "type": "string",
          "values": [
            "direct",
            "snapshot"
          ],
          "line": 138
        },
        {
          "name": "source_url",
          "type": "string",
          "required": true,
          "line": 139
        },
        {
          "name": "detected_type",
          "type": "string",
          "required": true,
          "values": [
            "repository",
            "user",
            "organization"
          ],
          "line": 140
        },
        {
          "name": "output_format",
          "type": "string",
          "required": true,
          "values": [
            "jsonld",
            "json"
          ],
          "line": 141
        },
        {
          "name": "output",
          "type": "V2JSONLDOutput (@context, @graph)",
          "required": true,
          "line": 142
        },
        {
          "name": "context_summary_markdown",
          "type": "string | null",
          "line": 143
        },
        {
          "name": "warnings",
          "type": "string",
          "many": true,
          "line": 144,
          "desc": "Fail-open stage failures and SHACL violations."
        },
        {
          "name": "stats",
          "type": "V2Stats",
          "required": true,
          "line": 145
        },
        {
          "name": "run_report",
          "type": "RunReport | null",
          "line": 146
        },
        {
          "name": "extraction_run",
          "type": "JSON-LD | null",
          "line": 152
        },
        {
          "name": "provenance",
          "type": "JSON-LD | null",
          "line": 155
        },
        {
          "name": "execution_profile",
          "type": "object | null",
          "line": 157
        },
        {
          "name": "substrate",
          "type": "JSON-LD named graphs | null",
          "line": 170
        }
      ]
    },
    {
      "id": "g-output",
      "schema": "graphs",
      "name": "urn:pulse:output:<run>:<platform>",
      "kind": "collection",
      "code": "substrate-proj",
      "path": "git_metadata_extractor/pipeline/stages/raw_projection.py",
      "line": 71,
      "desc": "One platform slice of one run: what that source asserted, in the open raw shapes. Append-only: a second run writes beside the first.",
      "fields": [
        {
          "name": "@id",
          "type": "graph IRI",
          "pk": true,
          "ref": "pulse-extraction-output",
          "refLabel": "same IRI",
          "soft": true
        },
        {
          "name": "nodes",
          "type": "Raw* shape nodes",
          "many": true,
          "desc": "Entities plus the profiles, memberships, deposits and contributions routed with their subject."
        },
        {
          "name": "pulse:partOfRun",
          "type": "IRI",
          "ref": "pulse-extraction-output",
          "refLabel": "anchor",
          "soft": true
        }
      ]
    },
    {
      "id": "g-meta",
      "schema": "graphs",
      "name": "urn:pulse:run:<run>#meta",
      "kind": "collection",
      "code": "substrate-write",
      "path": "git_metadata_extractor/pipeline/stages/substrate.py",
      "line": 54,
      "desc": "The extraction describing itself: outputs, the run, the agent and each output source snapshot. An entity here is a routing defect.",
      "fields": [
        {
          "name": "@id",
          "type": "graph IRI",
          "pk": true
        },
        {
          "name": "ExtractionOutput",
          "type": "node",
          "many": true,
          "ref": "pulse-extraction-output",
          "soft": true
        },
        {
          "name": "ExtractionRun",
          "type": "node",
          "ref": "pulse-extraction-run",
          "soft": true
        },
        {
          "name": "SoftwareAgent",
          "type": "node",
          "ref": "prov-software-agent",
          "soft": true
        },
        {
          "name": "SourceSnapshot",
          "type": "node",
          "many": true,
          "ref": "pulse-source-snapshot",
          "soft": true
        }
      ]
    },
    {
      "id": "g-evidence",
      "schema": "graphs",
      "name": "urn:pulse:run:<run>#evidence",
      "kind": "collection",
      "code": "substrate-write",
      "path": "git_metadata_extractor/pipeline/run.py",
      "line": 1119,
      "desc": "The request-local evidence trace (mapping activities, fingerprints). Never read by the unifier.",
      "fields": [
        {
          "name": "@id",
          "type": "graph IRI",
          "pk": true
        },
        {
          "name": "nodes",
          "type": "evidence trace",
          "many": true
        }
      ]
    },
    {
      "id": "g-canonical",
      "schema": "graphs",
      "name": "urn:pulse:graph:canonical",
      "kind": "collection",
      "code": "write-canonical",
      "path": "git_metadata_extractor/unify/runner.py",
      "line": 63,
      "desc": "The unified graph in the closed canonical shapes. A pure function of the substrate: replaced (DROP + load) on every pass, only after it validates.",
      "fields": [
        {
          "name": "@id",
          "type": "graph IRI",
          "pk": true
        },
        {
          "name": "nodes",
          "type": "canonical shape nodes",
          "many": true
        }
      ]
    },
    {
      "id": "g-prov",
      "schema": "graphs",
      "name": "urn:pulse:graph:prov",
      "kind": "collection",
      "code": "prov-writer",
      "path": "git_metadata_extractor/unify/provenance.py",
      "line": 73,
      "desc": "RDF-star annotations on contested selections only, plus samePersonAs / sameOrganizationAs links. Upserted: counters and first-seen dates carry forward.",
      "fields": [
        {
          "name": "@id",
          "type": "graph IRI",
          "pk": true
        },
        {
          "name": "<< s p o >>",
          "type": "quoted triple",
          "many": true
        },
        {
          "name": "prov:wasDerivedFrom",
          "type": "IRI",
          "ref": "g-output",
          "refLabel": "winning slice",
          "soft": true
        },
        {
          "name": "pulse:observationKind",
          "type": "xsd:string"
        },
        {
          "name": "pulse:observationCount",
          "type": "xsd:integer"
        },
        {
          "name": "pulse:firstObservedOn",
          "type": "xsd:dateTime"
        },
        {
          "name": "pulse:lastConfirmedOn",
          "type": "xsd:dateTime"
        },
        {
          "name": "pulse:samePersonAs",
          "type": "IRI",
          "many": true,
          "desc": "subPropertyOf skos:exactMatch, not owl:sameAs."
        }
      ]
    },
    {
      "id": "strict-article",
      "schema": "strict",
      "name": "ArticleShape",
      "iri": "pulse:ArticleShape.schema.json",
      "path": "git_metadata_extractor/schema/json/strict/article.schema.json",
      "line": 1,
      "desc": "Schema for validating Article entities following Open Pulse Ontology v2.1.2. ID hierarchy: doi → infoscienceArticleIdentifier → uuid. Cross-references use hierarchical IDs when available.",
      "fields": [
        {
          "name": "id",
          "type": "string",
          "pk": true,
          "desc": "Resolved hierarchical identifier (first non-null in priority: doi → infoscienceArticleIdentifier → uuid)",
          "line": 20
        },
        {
          "name": "type",
          "type": "string",
          "required": true,
          "values": [
            "schema:ScholarlyArticle"
          ],
          "line": 24
        },
        {
          "name": "shacl",
          "type": "string",
          "required": true,
          "values": [
            "pulse:ArticleShape"
          ],
          "line": 28
        },
        {
          "name": "identifiers",
          "type": "object (uuid, source ids)",
          "required": true,
          "line": 32
        },
        {
          "name": "idSource",
          "type": "string",
          "required": true,
          "values": [
            "schema:identifier",
            "pulse:infoscienceArticleIdentifier",
            "uuid"
          ],
          "line": 58
        },
        {
          "name": "schema:name",
          "type": "string",
          "required": true,
          "desc": "Article title",
          "line": 66
        },
        {
          "name": "schema:identifier",
          "type": "string",
          "required": true,
          "desc": "DOI identifier (required per SHACL minCount 1)",
          "line": 71
        },
        {
          "name": "schema:datePublished",
          "type": "string",
          "required": true,
          "desc": "Publication date in ISO 8601 date format (YYYY-MM-DD)",
          "line": 76
        },
        {
          "name": "schema:author",
          "type": "string[]",
          "required": true,
          "many": true,
          "line": 81
        },
        {
          "name": "pulse:infoscienceArticleIdentifier",
          "type": "string | null",
          "line": 89
        },
        {
          "name": "schema:sourceOrganization",
          "type": "string | null",
          "desc": "Reference to OrganizationShape hierarchical ID (ror, infoscienceOrganizationIdentifier, githubOrganizationHandle, or uuid)",
          "line": 96
        }
      ],
      "code": "strict-schemas"
    },
    {
      "id": "strict-contribution",
      "schema": "strict",
      "name": "ContributionShape",
      "iri": "pulse:ContributionShape.schema.json",
      "path": "git_metadata_extractor/schema/json/strict/contribution.schema.json",
      "line": 1,
      "desc": "Schema for validating Contribution entities following Open Pulse Ontology v2.1.2. ID hierarchy: composite (personId_repoId) → uuid",
      "fields": [
        {
          "name": "id",
          "type": "string",
          "pk": true,
          "desc": "Resolved hierarchical identifier (composite format: personId_repoId, or uuid fallback)",
          "line": 10
        },
        {
          "name": "type",
          "type": "string",
          "required": true,
          "values": [
            "pulse:Contribution"
          ],
          "line": 14
        },
        {
          "name": "shacl",
          "type": "string",
          "required": true,
          "values": [
            "pulse:ContributionShape"
          ],
          "line": 18
        },
        {
          "name": "identifiers",
          "type": "object (uuid, source ids)",
          "required": true,
          "line": 22
        },
        {
          "name": "idSource",
          "type": "string",
          "required": true,
          "values": [
            "pulse:composite",
            "uuid"
          ],
          "line": 37
        },
        {
          "name": "pulse:contributionTo",
          "type": "string",
          "required": true,
          "desc": "Reference to RepositoryShape ID (GitHub handle format: owner/repo)",
          "line": 41
        },
        {
          "name": "pulse:contributionCount",
          "type": "integer",
          "required": true,
          "desc": "Number of commits/contributions",
          "line": 45
        },
        {
          "name": "pulse:firstContributionDate",
          "type": "string | null",
          "desc": "First contribution datetime in ISO 8601 format. Optional per SHACL.",
          "line": 50
        },
        {
          "name": "pulse:lastContributionDate",
          "type": "string | null",
          "desc": "Last contribution datetime in ISO 8601 format. Optional per SHACL.",
          "line": 55
        },
        {
          "name": "schema:author",
          "type": "string",
          "required": true,
          "desc": "Reference to PersonShape ID (hierarchical)",
          "line": 65
        }
      ],
      "code": "strict-schemas"
    },
    {
      "id": "strict-membership",
      "schema": "strict",
      "name": "MembershipShape",
      "iri": "pulse:MembershipShape.schema.json",
      "path": "git_metadata_extractor/schema/json/strict/membership.schema.json",
      "line": 1,
      "desc": "Schema for validating Membership entities following Open Pulse Ontology v2.1.2. ID hierarchy: composite (personId_orgId) → uuid",
      "fields": [
        {
          "name": "id",
          "type": "string",
          "pk": true,
          "desc": "Resolved hierarchical identifier (composite format: personId_orgId, or uuid fallback)",
          "line": 10
        },
        {
          "name": "type",
          "type": "string",
          "required": true,
          "values": [
            "org:Membership"
          ],
          "line": 14
        },
        {
          "name": "shacl",
          "type": "string",
          "required": true,
          "values": [
            "pulse:MembershipShape"
          ],
          "line": 18
        },
        {
          "name": "identifiers",
          "type": "object (uuid, source ids)",
          "required": true,
          "line": 22
        },
        {
          "name": "idSource",
          "type": "string",
          "required": true,
          "values": [
            "pulse:composite",
            "uuid"
          ],
          "line": 37
        },
        {
          "name": "org:organization",
          "type": "string",
          "required": true,
          "desc": "Reference to OrganizationShape ID (hierarchical)",
          "line": 41
        },
        {
          "name": "org:role",
          "type": "string | null",
          "desc": "Role or position title within the organization. Optional per SHACL (maxCount 1).",
          "line": 45
        },
        {
          "name": "time:hasBeginning",
          "type": "string | null",
          "desc": "Start date in ISO 8601 date format (YYYY-MM-DD)",
          "line": 49
        },
        {
          "name": "time:hasEnd",
          "type": "string | null",
          "desc": "End date in ISO 8601 date format (YYYY-MM-DD)",
          "line": 54
        }
      ],
      "code": "strict-schemas"
    },
    {
      "id": "strict-organization",
      "schema": "strict",
      "name": "OrganizationShape",
      "iri": "pulse:OrganizationShape.schema.json",
      "path": "git_metadata_extractor/schema/json/strict/organization.schema.json",
      "line": 1,
      "desc": "Schema for validating Organization entities following Open Pulse Ontology v2.1.2. ID hierarchy: ror → infoscienceOrganizationIdentifier → githubOrganizationHandle → uuid. SHACL requires: schema:name AND at least ONE of (schema:identifier, pulse:githubOrganizationHandle, pulse:infoscienceOrganizationIdentifier).",
      "fields": [
        {
          "name": "id",
          "type": "string",
          "pk": true,
          "desc": "Resolved hierarchical identifier (first non-null in priority: ror → infoscienceOrganizationIdentifier → githubOrganizationHandle → uuid)",
          "line": 17
        },
        {
          "name": "type",
          "type": "string",
          "required": true,
          "values": [
            "org:Organization"
          ],
          "line": 21
        },
        {
          "name": "shacl",
          "type": "string",
          "required": true,
          "values": [
            "pulse:OrganizationShape"
          ],
          "line": 25
        },
        {
          "name": "identifiers",
          "type": "object (uuid, source ids)",
          "required": true,
          "line": 29
        },
        {
          "name": "idSource",
          "type": "string",
          "required": true,
          "values": [
            "pulse:ror",
            "pulse:infoscienceOrganizationIdentifier",
            "pulse:githubOrganizationHandle",
            "uuid"
          ],
          "line": 63
        },
        {
          "name": "schema:name",
          "type": "string",
          "required": true,
          "line": 72
        },
        {
          "name": "schema:identifier",
          "type": "string | null",
          "desc": "Canonical identifier (typically ROR URL). Optional per SHACL.",
          "line": 76
        },
        {
          "name": "pulse:githubOrganizationHandle",
          "type": "string | null",
          "line": 84
        },
        {
          "name": "pulse:infoscienceOrganizationIdentifier",
          "type": "string | null",
          "desc": "Infoscience organization identifier (UUID4 format).",
          "line": 91
        },
        {
          "name": "pulse:OrganizationType",
          "type": "string",
          "values": [
            "pulse:University",
            "pulse:ResearchInstitution",
            "pulse:GovernmentAgency",
            "pulse:SoftwareProject",
            "pulse:PrivateCompany",
            "pulse:NonProfitOrganization",
            "pulse:CommunitySpace",
            "pulse:OtherOrganizationType"
          ],
          "line": 99
        },
        {
          "name": "pulse:githubOrgFollowers",
          "type": "integer | null",
          "line": 112
        },
        {
          "name": "org:hasUnit",
          "type": "string[]",
          "many": true,
          "line": 119
        },
        {
          "name": "org:unitOf",
          "type": "string[]",
          "many": true,
          "line": 126
        },
        {
          "name": "pulse:owns",
          "type": "string[]",
          "many": true,
          "line": 133
        }
      ],
      "code": "strict-schemas"
    },
    {
      "id": "strict-person",
      "schema": "strict",
      "name": "PersonShape",
      "iri": "pulse:PersonShape.schema.json",
      "path": "git_metadata_extractor/schema/json/strict/person.schema.json",
      "line": 1,
      "desc": "Schema for validating Person entities following Open Pulse Ontology v2.1.2. ID hierarchy: orcid → infosciencePersonIdentifier → githubUsername → uuid",
      "fields": [
        {
          "name": "id",
          "type": "string",
          "pk": true,
          "desc": "Resolved hierarchical identifier (first non-null in priority: orcid → infosciencePersonIdentifier → githubUsername → uuid)",
          "line": 17
        },
        {
          "name": "type",
          "type": "string",
          "required": true,
          "values": [
            "schema:Person"
          ],
          "line": 21
        },
        {
          "name": "shacl",
          "type": "string",
          "required": true,
          "values": [
            "pulse:PersonShape"
          ],
          "line": 25
        },
        {
          "name": "identifiers",
          "type": "object (uuid, source ids)",
          "required": true,
          "line": 29
        },
        {
          "name": "idSource",
          "type": "string",
          "required": true,
          "values": [
            "pulse:orcid",
            "pulse:infosciencePersonIdentifier",
            "pulse:githubUsername",
            "uuid"
          ],
          "line": 63
        },
        {
          "name": "schema:name",
          "type": "string",
          "required": true,
          "line": 72
        },
        {
          "name": "schema:email",
          "type": "string",
          "line": 76
        },
        {
          "name": "schema:url",
          "type": "string (uri) | null",
          "line": 80
        },
        {
          "name": "pulse:githubUsername",
          "type": "string | null",
          "line": 87
        },
        {
          "name": "pulse:orcidIdentifier",
          "type": "string | null",
          "line": 94
        },
        {
          "name": "pulse:infosciencePersonIdentifier",
          "type": "string | null",
          "line": 101
        },
        {
          "name": "org:hasMembership",
          "type": "string[]",
          "many": true,
          "line": 108
        },
        {
          "name": "pulse:hasContribution",
          "type": "string[]",
          "many": true,
          "line": 115
        },
        {
          "name": "pulse:owns",
          "type": "string[]",
          "many": true,
          "line": 122
        }
      ],
      "code": "strict-schemas"
    },
    {
      "id": "strict-repository",
      "schema": "strict",
      "name": "RepositoryShape",
      "iri": "pulse:RepositoryShape.schema.json",
      "path": "git_metadata_extractor/schema/json/strict/repository.schema.json",
      "line": 1,
      "desc": "Schema for validating Repository entities following Open Pulse Ontology v2.1.2. ID hierarchy: githubRepositoryHandle → doi → uuid",
      "fields": [
        {
          "name": "id",
          "type": "string",
          "pk": true,
          "desc": "Resolved hierarchical identifier (first non-null in priority: githubRepositoryHandle → doi → uuid)",
          "line": 19
        },
        {
          "name": "type",
          "type": "string",
          "required": true,
          "values": [
            "schema:SoftwareSourceCode"
          ],
          "line": 23
        },
        {
          "name": "shacl",
          "type": "string",
          "required": true,
          "values": [
            "pulse:RepositoryShape"
          ],
          "line": 27
        },
        {
          "name": "identifiers",
          "type": "object (uuid, source ids)",
          "required": true,
          "line": 31
        },
        {
          "name": "idSource",
          "type": "string",
          "required": true,
          "values": [
            "pulse:githubRepositoryHandle",
            "schema:citation",
            "uuid"
          ],
          "line": 57
        },
        {
          "name": "schema:name",
          "type": "string",
          "required": true,
          "line": 65
        },
        {
          "name": "pulse:githubRepositoryHandle",
          "type": "string",
          "required": true,
          "line": 69
        },
        {
          "name": "pulse:repositoryType",
          "type": "string",
          "values": [
            "pulse:Software",
            "pulse:Data",
            "pulse:Documentation",
            "pulse:EducationalResource",
            "pulse:Other"
          ],
          "desc": "Repository type. Optional per SHACL.",
          "line": 73
        },
        {
          "name": "pulse:discipline",
          "type": "string[]",
          "many": true,
          "values": [
            "wd:Q1254373",
            "wd:Q101333",
            "wd:Q1071",
            "wd:Q11680831",
            "wd:Q12271",
            "wd:Q12483",
            "wd:Q18351432",
            "wd:Q188847",
            "wd:Q192386",
            "wd:Q21201",
            "wd:Q2167061",
            "wd:Q2329",
            "wd:Q23404",
            "wd:Q2878974",
            "wd:Q309",
            "wd:Q333",
            "wd:Q3353193",
            "wd:Q34749",
            "wd:Q3606845",
            "wd:Q395",
            "wd:Q413",
            "wd:Q420",
            "wd:Q42240",
            "wd:Q428691",
            "wd:Q43035",
            "wd:Q4830453",
            "wd:Q580689",
            "wd:Q5891",
            "wd:Q7112556",
            "wd:Q7163",
            "wd:Q735",
            "wd:Q7748",
            "wd:Q77590",
            "wd:Q7991",
            "wd:Q8008",
            "wd:Q80083",
            "wd:Q8078",
            "wd:Q8134",
            "wd:Q8162",
            "wd:Q816264",
            "wd:Q8242",
            "wd:Q83588",
            "wd:Q8434",
            "wd:Q843601",
            "wd:Q9174",
            "wd:Q9418"
          ],
          "line": 84
        },
        {
          "name": "schema:author",
          "type": "string[]",
          "required": true,
          "many": true,
          "desc": "Observed Person authors. May be empty when evidence is missing; canonical SHACL reports its author minCount as a warning.",
          "line": 139
        },
        {
          "name": "pulse:githubRepoStars",
          "type": "integer | null",
          "line": 147
        },
        {
          "name": "pulse:githubRepoForks",
          "type": "integer | null",
          "line": 154
        },
        {
          "name": "schema:dateCreated",
          "type": "string | null",
          "desc": "ISO 8601 datetime format",
          "line": 161
        },
        {
          "name": "schema:license",
          "type": "string (uri) | null",
          "desc": "SPDX license IRI",
          "line": 169
        },
        {
          "name": "schema:citation",
          "type": "string (uri) | null",
          "desc": "DOI URL for citation",
          "line": 177
        },
        {
          "name": "schema:programmingLanguage",
          "type": "string[]",
          "many": true,
          "line": 185
        },
        {
          "name": "pulse:ownedBy",
          "type": "string | null",
          "desc": "Reference to PersonShape or OrganizationShape ID (hierarchical)",
          "line": 191
        },
        {
          "name": "pulse:isForkOf",
          "type": "string | null",
          "desc": "Reference to parent RepositoryShape ID (GitHub handle)",
          "line": 198
        }
      ],
      "code": "strict-schemas"
    }
  ],
  relations: [
    {
      "from": "strict-person",
      "to": "person",
      "kind": "maps",
      "label": "project_canonical"
    },
    {
      "from": "strict-organization",
      "to": "org-organization",
      "kind": "maps",
      "label": "project_canonical"
    },
    {
      "from": "strict-repository",
      "to": "software-source-code",
      "kind": "maps",
      "label": "project_canonical"
    },
    {
      "from": "strict-membership",
      "to": "org-membership",
      "kind": "maps",
      "label": "project_canonical"
    },
    {
      "from": "strict-contribution",
      "to": "pulse-contribution",
      "kind": "maps",
      "label": "project_canonical"
    },
    {
      "from": "strict-article",
      "to": "scholarly-article",
      "kind": "maps",
      "label": "project_canonical"
    },
    {
      "from": "api-extract-job.request",
      "to": "api-extract-request",
      "kind": "contains"
    },
    {
      "from": "api-extract-job.result",
      "to": "api-extract-response",
      "kind": "contains"
    },
    {
      "from": "responses.value",
      "to": "api-extract-job",
      "kind": "contains",
      "label": "v2-extract-job rows"
    },
    {
      "from": "responses.value",
      "to": "api-extract-response",
      "kind": "contains",
      "label": "pipeline rows"
    },
    {
      "from": "api-extract-response.output",
      "to": "software-source-code",
      "kind": "contains",
      "label": "@graph (canonical)"
    },
    {
      "from": "api-extract-response.extraction_run",
      "to": "pulse-extraction-run",
      "kind": "contains"
    },
    {
      "from": "api-extract-response.substrate",
      "to": "g-output",
      "kind": "maps",
      "label": "same named graphs"
    },
    {
      "from": "g-canonical.nodes",
      "to": "software-source-code",
      "kind": "contains",
      "label": "canonical nodes"
    }
  ]
};
