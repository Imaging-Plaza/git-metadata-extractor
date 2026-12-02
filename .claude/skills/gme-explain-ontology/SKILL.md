---
name: gme-explain-ontology
description: Build a self-contained HTML page that explains the Open Pulse Ontology as git-metadata-extractor uses it (the raw/canonical/provenance layers, every SHACL shape with cardinalities and value types, identifier conventions, the unifier's merge dispositions, enumerations, and interactive class diagrams), optionally with an introduction written for a specific audience. Use for onboarding, for explaining a class or property, or when someone asks for an ontology overview they can share.
argument-hint: "[audience or focus, e.g. 'new backend dev' or 'how people and profiles relate']"
---

# Explain the ontology as an HTML page

`scripts/explain/ontology_page.py` renders the reference part deterministically
from the **prepared** ontology, through the same SHACL reader that generates the
models (`scripts/v2/ontology_reader.py`). The page therefore describes exactly
what the service validates. Your job is to make sure the inputs are right, and
optionally to add a short narrative for the requested audience or focus:
`$ARGUMENTS`.

`PY` is the project interpreter (`.venv/bin/python`, or
`.venv-win/Scripts/python.exe` on a Windows host).

## 1. Make sure the ontology is prepared

```bash
PY scripts/v2/prepare_ontology.py --check
```

If it fails, the submodule is missing or unpatched:
`git submodule update --init --recursive vendor/open-pulse-ontology`, then
`PY scripts/v2/prepare_ontology.py`. That rewrites the submodule's working tree
to pin + `ontology/patches/`, which is its normal prepared state. Tell the user.
The page also shows a warning banner when the check fails.

## 2. Optional: write the narrative

Do this when an audience or focus was given, or when the user wants more than
the reference. Ground every claim in sources. Never describe the ontology from memory:

- the shapes: `PY scripts/v2/ontology_reader.py vendor/open-pulse-ontology/src/ontology/ontology-shapes-canonical.ttl --shape PersonShape`
  (also `-raw.ttl`, `-provenance.ttl`)
- term definitions: `skos:definition` in `vendor/open-pulse-ontology/src/ontology/ontology-definitions-*.ttl`
- GME's conventions: AGENTS.md sections *Output shape*, *Substrate layer*,
  *Unification*, *Identifier conventions*, and `docs/v2-pipeline.md`
- merge behaviour: `git_metadata_extractor/mapping/config/policies/merge.yaml`
- if a real extraction is at hand (`data/dev-instance/*.json`), one concrete
  example node beats an abstract paragraph

Write an **HTML fragment** (no `<html>`, `<head>` or `<script>`) to the session
scratchpad, for example `narrative.html`. Use `<p>`, `<h3>`, `<ul>`, `<code>`
and small `<table>`s, 150-400 words. Lead with what the reader needs, link to
the reference below with fragment ids (`#shape-canonical-PersonShape`,
`#shape-raw-RawPersonShape`, `#enum-PlatformEnumeration`, `#unifier`), and say
plainly where the ontology is silent or GME decides something itself.

## 3. Render

```bash
PY scripts/explain/ontology_page.py [--out data/explain/ontology.html] [--narrative <fragment>]
```

The default output, `data/explain/ontology.html`, is git-ignored. Generated
pages are artefacts: don't commit them. Report the path.

The one committed copy is the page the docs publish,
`docs/architecture/ontology/index.html` (nav: *Architecture → Ontology
(interactive)*). `just docs-ontology` (`ontology_page.py --docs`) writes it
without a narrative or a timestamp; `--docs --check` compares, and
`tests/v2/test_explain_pages.py` fails while it is stale. Regenerate and commit
it with any change to the ontology pin, `ontology/patches/`, `merge.yaml` or
the script. If the user wants a
link to share, offer to publish it as an Artifact (it holds no personal data),
but ask first.

## What the page contains

- the three layers and the projection/unification flow
- per layer: an interactive class diagram (hover highlights links, click jumps
  to the shape), then one card per `sh:NodeShape`: target class, definition,
  open/closed, identity alternatives (`sh:or`), GME `@id` convention, unifier
  match keys, and a property table (cardinality, datatype/class/pattern,
  meaning, and for canonical the merge disposition, mirroring
  `unify.policy.MergePolicy.disposition`)
- the merge dispositions explained, then every enumeration with members
  (filterable for the 1,600+ disciplines)

## If the page looks wrong

The page is a view of the ontology, so fix the source rather than the output:
shapes and definitions come from the submodule plus `ontology/patches/` (see
`ontology/patches/README.md`), dispositions from `merge.yaml`, and the
identifier text, layer text and diagram positions from constants at the top of
`scripts/explain/ontology_page.py`. After changing the script, run
`PY -m pytest tests/v2/test_explain_pages.py`.
