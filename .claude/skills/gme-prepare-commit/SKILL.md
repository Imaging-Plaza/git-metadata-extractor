---
name: gme-prepare-commit
description: Prepare a git-metadata-extractor commit. Pick the files that belong to it, run the pre-commit hooks, ruff and the test/CI gates those files call for, scan for secrets and never-commit paths, review the diff against AGENTS.md, and draft a commit message without trailers or attribution. Commit only when asked. Use before any commit, or when asked to prepare, check or review a change for committing.
argument-hint: "[PATH ...] [--full] [--all-hooks] [commit]"
---

# Prepare a commit

`PY` is the project interpreter: `.venv/bin/python` in the devcontainer, or
`.venv-win/Scripts/python.exe` on a Windows host. The checks live in
`scripts/dev/prepare_commit.py` (`just prepare-commit` runs it) and are tested
in `tests/dev/test_prepare_commit.py`.

Arguments: `$ARGUMENTS`. PATHs narrow the selection, and `--full` and
`--all-hooks` pass through to the helper. `commit` means the user has already
asked for the commit once everything is clean.

## 1. Scope: which files are this commit

```bash
PY scripts/dev/prepare_commit.py plan
```

This lists every change git could commit (index and worktree columns, `??`
for untracked files) and the checks a run would do. Other sessions and people
work in this tree too, so the commit holds only what this task changed:

- Files you edited for this task, or the user named, go in.
- Leave out everything else. Mention it, and don't stage, revert or reformat it.
- If you can't tell whether a change is yours, ask.
- If one file mixes your change with someone else's, stop and ask. Partial
  staging is the user's call.

Run `plan PATH ...` again with the chosen paths. That list is the commit.

## 2. Run the checks

```bash
PY scripts/dev/prepare_commit.py run PATH ...           # add --full before a push or PR
```

| Check | What it is | When it fails |
|---|---|---|
| `pre-commit` | the hooks in `.pre-commit-config.yaml` on the selected files, except the two ruff hooks (see *Whole-file ruff hooks*) | **WARN**: a fixer changed whitespace or end-of-file in place, so re-read those files' diff. **FAIL**: fix the file (YAML/JSON/TOML syntax, conflict markers). The first run installs the hook environments (network). |
| `ruff-check` | the pinned ruff, judged against HEAD: only violations the change introduced (on a changed line, or of a rule whose count in the file rose) | Fix the code. Add a `noqa` only with a reason the rule doesn't apply there. Violations already in the file aren't this commit's job. |
| `ruff-format` | whole-file formatting for new files and files formatted at HEAD; changed hunks only, elsewhere | Run the listed commands in the order given (hunks are listed bottom-up, so the line numbers hold), then re-read the diff. Never reformat a whole legacy file in a feature commit. |
| `tests-v2` | the scoped v2 suite exactly as CI runs it (about 30 s with xdist) | See below. |
| `v2-models-check`, `ontology-*-check`, `mapping-check` | generated models, prepared ontology, mapping config | Regenerate with the matching `just` recipe and include the output in the commit. A `v2-models-check` **SKIP** that lists version pins means this interpreter's codegen or ruff differs from the `dev` extra. Its output would drift byte for byte, so install the pinned versions before regenerating, never after. |
| `tests-dev`, `sources-check`, `tests-docs`, `docs-build` | dev tooling, sources lock pairing, docs | Fix, or report a SKIP (tool not installed, e.g. `mkdocs` for `docs-build`) as *not run*, never as passed. |
| scan | known token formats, values of secret-named variables from `.env` or the environment (by name only), never-commit paths, nested repositories, files over 1 MiB | **BLOCK** stops the commit. Remove the value or the path; never print the secret to confirm it. |

**A failing test outside the selection** may come from parallel work, because
the suite runs on the whole working tree. Check whether the failing test, or
the code it exercises, is among the *Not selected* paths. To prove the commit
stands alone, run it in a scratch worktree. Its ontology-backed tests skip
until `scripts/v2/prepare_ontology.py` has run there: `vendor/` is ignored.

```bash
git worktree add --detach <scratchpad>/wt HEAD
# copy the selected files into <scratchpad>/wt at the same paths, then:
cd <scratchpad>/wt && PY scripts/dev/prepare_commit.py run --full
git worktree remove --force <scratchpad>/wt
```

Notes the helper prints (contract tests, Docker images, CI files) mark checks
it can't run. Report those as not run.

## 3. Review the diff

Read the whole change: `git diff HEAD -- PATH ...`, plus every new file in
full. Review it against [review-checklist.md](review-checklist.md). Report the
findings in three groups:

- **blocker**: must be fixed before committing,
- **should fix**: a real problem, fixable within this task's scope,
- **note**: worth knowing, no action needed.

Fix blockers and should-fix items that are within this task's scope. Ask
about anything beyond it. For a deeper bug hunt, the user can run
`/code-review`.

## 4. Commit message

Write the message to a file in your scratchpad, not in the repository. Follow
`git log --oneline -15`:

- an imperative subject of at most 72 characters, with no trailing period or tag prefix,
- a blank line,
- a body that says why, and what behaviour changed.

No `Co-Authored-By`, no "Generated with", no tool credit. `settings.json`
disables Claude's own attribution, so don't add one by hand. The last
paragraph must not consist of `Key: value` lines: git would parse them as
trailers.

```bash
PY scripts/dev/prepare_commit.py message <file>
```

## 5. Commit, only when asked

If the user asked for the commit (the `commit` argument, or in words) and
steps 2–4 are clean or the user accepted what remains:

```bash
git add -- PATH ...
git diff --cached --stat                      # exactly the selection, nothing more
git commit -F <file>
git log -1 --format=%B | git interpret-trailers --parse   # must print nothing
git show --stat HEAD
```

Otherwise stop: present the results and the draft message, and ask.

Never do any of these:

- `git add -A`, `git add .` or `git commit -a`,
- `--no-verify`, or amending or rewriting commits this session didn't create,
- pushing: work stays local unless publication is requested,
- staging `dev/` (including the separate `dev/open-pulse-sources` repository),
  `data/` or `.env`.

A change in `dev/open-pulse-sources` is a commit in that repository, with its
own checks. Afterwards, update `config/services/sources.lock.json` deliberately
and validate the pairing (`just sources-check`), as AGENTS.md
*Workspace and branches* describes.

## 6. Report

Follow the AGENTS.md reporting contract:

- the files committed, or proposed for the commit,
- the behaviour change,
- each check's status line, and the review findings,
- anything skipped or not run,
- the paths left out of the commit,
- risks and follow-ups.

## Whole-file ruff hooks

`ruff-check` (with `--fix`) and `ruff-format` in `.pre-commit-config.yaml`
use the same ruff version as the `dev` extra pin (`tests/dev` keeps the two
equal). They rewrite whole files, though, and about 185 package modules
predate `ruff format`. One changed line in `pipeline/run.py` would bring
about 100 lines of hook output. So the helper skips them and judges the change
alone; `--all-hooks` runs them as configured. Someone who runs
`pre-commit install` gets that whole-file behaviour on every commit, until
the codebase is formatted in one dedicated commit.
