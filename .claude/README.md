# Shared Claude Code setup

This directory is checked in so everyone working on git-metadata-extractor gets
the same project skills and settings. `AGENTS.md` at the repository root
remains the agent guide; this directory only adds tooling around it.

## Skills

Invoke with `/<name>` in Claude Code, or just describe the task: Claude loads a
skill when the request matches its description.

| Skill | What it does | Backed by |
|---|---|---|
| `/gme-dev-instance` | start, check, smoke-test and stop a local API (uvicorn + reload; mock providers, or live APIs with a GIMIE sidecar) | `scripts/dev/instance.py` |
| `/gme-prod-instance` | preflight, bring up, fill the EPFL Graph index, verify and tear down the production-shaped Compose stack, locally or on a Docker host | `tools/deploy/docker-compose.yml`, `scripts/dev/instance.py preflight` |
| `/gme-explain-ontology` | self-contained HTML explainer of the Open Pulse Ontology as GME validates it | `scripts/explain/ontology_page.py` |
| `/gme-explain-data` | self-contained HTML explainer of one extraction result | `scripts/explain/data_page.py` |
| `/gme-prepare-release` | choose the version, complete the CHANGELOG, check the sources pairing and gates, bump, preview the exact release notes; publishes only when asked | `scripts/dev/prepare_release.py` |
| `/gme-prepare-commit` | pick the commit's files, run hooks, ruff and the CI gates they need, scan for secrets, review the diff, draft a trailer-free message; commits only when asked | `scripts/dev/prepare_commit.py` |
| `/gme-update-architecture` | find what drifted in the C4 architecture explorer, relink moved lines, update the model, brief and architecture docs, rebuild with the c4-model-agentic-plugin and verify | `scripts/docs/architecture_explorer.py` |

The skills are thin. The behaviour lives in the scripts, which work without
Claude too (`just dev-up`, `just explain-ontology`, ...) and are covered by
`tests/dev/test_instance.py`, `tests/dev/test_prepare_commit.py`,
`tests/dev/test_prepare_release.py`, `tests/docs/test_architecture_explorer.py` and
`tests/v2/test_explain_pages.py`. Generated
pages and responses go to the git-ignored `data/`, because extraction output
contains personal data.

## Settings

`settings.json` is shared. It turns off Claude's commit trailer and PR footer
(`attribution` with empty strings, plus the legacy `includeCoAuthoredBy: false`
for older clients): commits and pull requests carry no co-author or tool
attribution. Personal permissions, extra directories and anything
machine-specific belong in `settings.local.json`, which stays ignored.

## Adding a skill

Create `.claude/skills/<name>/SKILL.md` with `name` and `description`
frontmatter. `.gitignore` already admits `.claude/skills/`. Keep reusable logic
in `scripts/` with tests in `tests/`, as AGENTS.md asks, and make the skill
point at it.
