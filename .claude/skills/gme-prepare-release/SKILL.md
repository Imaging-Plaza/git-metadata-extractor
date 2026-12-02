---
name: gme-prepare-release
description: Prepare a git-metadata-extractor release. Choose the version from the CHANGELOG and the commits since the last tag, complete the Unreleased entries, check the open-pulse-sources pairing and the release gates, bump pyproject.toml, uv.lock and CHANGELOG.md, preview the exact GitHub Release notes CI will publish, and commit the release preparation. Publishing (push, PRs to main, docs deployment) happens only when explicitly asked. Use when someone wants to cut, prepare or check a release, write the changelog, or bump the version.
argument-hint: "[VERSION | patch | minor | major | rc] [publish]"
---

# Prepare a release

`PY` is `.venv/bin/python` (devcontainer) or `.venv-win/Scripts/python.exe`
(Windows host). The helper is `scripts/dev/prepare_release.py` (`just
release-check`, `release-bump`, `release-notes`), tested in
`tests/dev/test_prepare_release.py`.

Arguments: `$ARGUMENTS`. The argument is a version, or the kind of release.
`publish` means the user has already asked for the outward-facing steps in
section 7.

## How a release happens here

- **The version has one source:** `version` in `pyproject.toml`, plus the
  project's own entry in `uv.lock`. The service reads the installed package
  metadata at runtime, so `/v2/health`, the OpenAPI version and the
  `prov:SoftwareAgent` `schema:softwareVersion` follow it.
- **Not bumped by a release:** the ontology (submodule plus
  `ontology/patches/`), the sources lock, the `/v2` path, and each mapping
  YAML's own `version`.
- **A push to `main` is the release.** `publish_image_in_GHCR.yaml` builds the
  image and tags it `latest` and `<version>`. It then creates the GitHub
  Release `v<version>` and its tag, with that version's CHANGELOG section as
  the body. Three consequences follow:
  - A merge to `main` without a new version overwrites the published
    `:<version>` image and rewrites that release.
  - The workflow creates the tag with its own token, which starts no other
    workflow. So `docs_pages.yml` doesn't publish the versioned docs: run
    `just docs-deploy-release <version>` afterwards.
  - Don't push `v*` tags by hand. Releases are tagged on the `develop` → `main`
    merge commit, which is what the workflow tags.
- **CI reads the notes with an awk regex.** The bracketed version becomes a
  character class, so the first `## [` heading containing any of the version's
  characters wins. A missing section silently reuses an older one, and a
  pre-release (`r`/`c` are in "Unreleased") gets the Unreleased section. The
  helper's `check` and `notes` emulate this exactly and block when the
  published body would be wrong.

## 1. Status

```bash
PY scripts/dev/prepare_release.py check
```

This prints the current version, the last tag and the commits since it, the
Unreleased entries by section, and the next patch, minor and major versions.

## 2. Choose the version

Propose one, with reasons. The user decides, and nothing is bumped before they
do.

- **major**: something consumers rely on breaks: a removed or renamed
  endpoint, field or env var, a changed default that changes output, or a
  `/v2/extract` graph-shape change (the graph is the contract).
- **minor**: new capability, nothing broken.
- **patch**: fixes and documentation only.
- **`X.Y.ZrcN`**: a candidate. See *Known issues* before choosing one.

## 3. Complete the CHANGELOG

Compare `## [Unreleased]` against `git log --oneline v<last>..HEAD`. The last
tag doesn't need to be an ancestor of HEAD; the range still holds only what
came after it.

- **Coverage:** every user-visible change needs an entry. That covers API,
  output shape, env vars and their defaults, pipeline stages, dependencies,
  deployment and documentation. Internal refactors and test-only changes
  don't.
- **Style:** match the existing entries: a bold lead sentence, then why it
  matters, under `### Added` / `### Changed` / `### Fixed` / `### Removed`.
  Mark breaking changes in the heading, as 3.0.0 does with
  `### Removed (breaking — …)`.
- **Traceability:** every entry must trace to commits. Don't invent entries,
  and don't rewrite released sections.
- **Review:** show the user what you added before going on.

## 4. Readiness

```bash
PY scripts/dev/prepare_release.py check VERSION
```

| Finding | What to do |
|---|---|
| uncommitted paths | The release commit holds `pyproject.toml`, `uv.lock`, `CHANGELOG.md` and docs only. Commit other work separately (`gme-prepare-commit`) or leave it out. |
| tag exists / not after | Pick another version. Never reuse or move a tag. |
| CI would publish a different section | The GitHub Release body would be wrong. See *Known issues*; don't "fix" it by reordering released sections. |
| sources lock not stable | A stable release pairs with a stable sources version (`docs/cross-repo-contract.md`, release order). The sources release comes first, in its own repository. Then update `config/services/sources.lock.json` deliberately and run `just sources-check`. Never edit the lock just to pass. |
| locked sources commit on no remote branch | Publish it first; CI fetches that exact commit. |

Then run the release gates on a clean tree:

```bash
PY scripts/dev/prepare_commit.py run --full     # every offline CI gate
```

- **No SKIPs at release time.** Install the `dev` extra (pinned codegen and
  ruff) and the `docs` extra so `v2-models-check` and `docs-build` really run.
- **Images:** CI also builds both images and smoke-tests them as a pair. With
  Docker available, run:

  ```bash
  docker build -t git-metadata-extractor:local -f tools/image/Dockerfile .
  docker build -t open-pulse-sources:local -f dev/open-pulse-sources/tools/image/Dockerfile dev/open-pulse-sources
  PY scripts/dev/smoke_sources.py
  ```

  The `gme-prod-instance` skill covers a full stack smoke. Its known issue
  (the image lacks the vendored ontology shapes) ships with any release image
  until it's fixed; say so in the report.

## 5. Bump

Do this only after the user has confirmed the version, and `check` shows no
BLOCK or the user has explicitly accepted it.

```bash
PY scripts/dev/prepare_release.py bump VERSION        # --date YYYY-MM-DD, default today
uv lock --check --offline                             # if uv is installed: the lock agrees
```

`bump` edits only the version line, the `uv.lock` entry, and the CHANGELOG
heading `## [VERSION] — DATE`, inserted under `## [Unreleased]`. It refuses
an existing tag, a version that isn't after the current one, or an empty
Unreleased section. Then:

- **Summary paragraph.** Add 2–4 sentences under the new heading: what the
  release is about, and what consumers must do. 3.0.0 is the model.
- **Major releases** need migration notes (`docs/migration-*.md`). If
  published schema or ontology artefacts change, `docs/releases/` needs them too.
- **Stale mentions.** `git grep -n "<previous version>" -- README.md docs`,
  then update only mentions of the GME release, not ontology or sources
  versions or historical notes.
- **Preview.** Run `PY scripts/dev/prepare_release.py notes`. It prints
  exactly what the GitHub Release will say, and exits non-zero if CI would
  pick a different section.

## 6. Commit

Prepare the commit with `gme-prepare-commit` on the release paths. Follow
earlier release commits for the subject, `chore(release): X.Y.Z`, with a body
summarising the release. Commit when the user asked for it.

## 7. Publish: only when explicitly asked, confirming each step

Every step here is outward-facing. State what will happen, and get a yes for
each one.

1. If the pairing needs it, publish the sources release first (contract
   steps 1–3).
2. Push the branch, then open the PR to `develop`, then the `develop` → `main`
   PR. Merging into `main` is the release: image, GitHub Release, tag. The
   user merges, or explicitly asks you to.
3. When the workflow has finished, run `just docs-deploy-release X.Y.Z`. This
   needs an authenticated `gh` and runs the docs workflow on the new tag.
4. Verify:
   - `gh release view vX.Y.Z` matches the `notes` preview,
   - the `ghcr.io/<owner>/git-metadata-extractor:X.Y.Z` image exists,
   - the docs show X.Y.Z as `stable`.
5. Deployments set `GME_IMAGE` and `SOURCES_IMAGE` explicitly (contract step 4).

Never push a tag by hand, force-push, move a published tag, or publish over a
BLOCK the user hasn't accepted.

## 8. Report

- the version, and why it was chosen,
- the files changed,
- `check` and the gates' results, including SKIPs and anything not run,
- the notes preview,
- the publication steps still to do,
- risks.

## Known issues (as of 2026-12-02)

- **The release-notes extraction.** In `publish_image_in_GHCR.yaml`, a
  pre-release can't get its own notes, and a version without a section
  silently gets an older one. A literal match fixes both:
  `awk -v v="$VERSION" 'index($0, "## [" v "]") == 1 …'` in place of the
  `$0 ~ version` test. It's a CI change, so propose it rather than making it
  unasked. Until then, correct a pre-release's body by hand after publication.
- **The CHANGELOG header (line 5) is stale.** It still names "Open Pulse
  Ontology v2.1.2" and `src/v2/...`. Offer the fix during step 3.
