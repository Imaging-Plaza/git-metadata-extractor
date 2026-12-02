---
name: gme-explain-data
description: Build a self-contained HTML page that explains one git-metadata-extractor result (the canonical graph as an interactive network, every entity by class, the substrate's per-source slices, the run report, warnings and exclusions), optionally with a grounded written summary. Works from a saved /v2/extract or /v2/jobs response, or runs an extraction against a running instance first. Use when someone wants to understand, review or present what GME extracted for a repository, user or organization.
argument-hint: "<response.json | github-url> [audience or question]"
---

# Explain extracted data as an HTML page

Input: `$ARGUMENTS`. Either a JSON file (a `/v2/extract` response, a
`/v2/jobs/{id}` record, or a bare JSON-LD document) or a GitHub URL to extract.

`PY` is the project interpreter (`.venv/bin/python`, or
`.venv-win/Scripts/python.exe` on a Windows host).

## 1. Get the response

- **A file**: use it. It must be `output_format=jsonld` (the default). The flat
  `json` envelope isn't supported.
- **A URL**: extract it against a running instance and keep the response:
  - dev instance from `/gme-dev-instance`: `PY scripts/dev/instance.py smoke <url>`
  - another instance (e.g. the Compose stack): add `--api-url http://host:port --token-from-env`
  - nothing running: offer to start one. Mock mode only ever returns the
    fixture repository, so a real URL needs `up --mode live`.

  The smoke command requests `include_run_report=true` and prints where it
  saved the JSON (`data/dev-instance/<owner>--<repo>.json`). A substrate is
  present only when the server runs with `V2_SUBSTRATE_ENABLED=true`. A
  `cache_hit` run status means nothing was re-executed; use `--refresh` for a
  fresh run.

## 2. Render the ontology page once, for links

If `data/explain/ontology.html` doesn't exist, run
`PY scripts/explain/ontology_page.py` (see `/gme-explain-ontology`). The data
page links each class table to its shape card when given `--ontology-href ontology.html`
and both pages sit in the same directory.

## 3. Optional: write the summary

Write one when the user asked a question, named an audience, or wants a
review. Read the response yourself first (load the JSON with `PY` and
summarise. Don't paste it whole into the conversation). Then write an **HTML
fragment** (no `<script>`) to the session scratchpad, 150-400 words:

- what the root is, and what was found around it: counts by class, notable
  organizations, articles, how people were identified (ORCID vs GitHub-only)
- what is **missing or uncertain**: read `warnings`, `output.excluded_entities`,
  the run report's failed or skipped stages and failed retrievals
- every claim must trace to the JSON. Don't add facts about people or
  organizations from memory or the web.

Calibrate the claims the way the project does: SHACL conformance shows
structure, not factual accuracy. Contributor lists may be partial samples
(stated in warnings). An empty discipline means no evidence, not an error. A
missing author can legitimately produce a canonical warning. Hybrid/LLM
output can be wrong even when it validates.

## 4. Render

```bash
PY scripts/explain/data_page.py <response.json> --ontology-href ontology.html \
   [--out data/explain/<name>.html] [--narrative <fragment>]
```

The default output is `data/explain/<input-stem>.html` (git-ignored). Report
the path, plus a two-line summary of what the page shows.

## Privacy

Extraction output contains personal data gathered from public sources: names,
ORCID iDs, platform handles, affiliations. Keep pages local by default. Ask
before publishing one as an Artifact, attaching it anywhere or sending it to
anyone, and never commit generated pages or responses (`data/` is git-ignored
for this reason).

## Page sections

Summary tiles → interactive graph (profiles hidden by default, click a node for
its links, scroll to zoom) → one table per class (references link in-page) →
substrate slices, entities asserted by several sources with the properties each
contributed, source snapshots → run: `extraction_run`, stages, validation,
retrievals by provider → warnings grouped by stage, excluded entities. To change
the page, edit `scripts/explain/data_page.py` and run
`PY -m pytest tests/v2/test_explain_pages.py`.
