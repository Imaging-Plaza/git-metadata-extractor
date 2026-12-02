# Documentation publishing

The documentation is this MkDocs site, served from GitHub Pages with one
directory per version under `/docs/`. The site root opens the reference
documentation:

| URL, relative to the project site | Content |
|---|---|
| `/` | Redirects to `/docs/latest/` |
| `/docs/` | Documentation entry point |
| `/docs/latest/` | Reference docs built from `main` |
| `/docs/stable/` | Most recently published release reference |
| `/docs/<version>/` | A preserved reference version |
| `/docs/<version>/guide/` | The visual field guide of that version |

The project site root is
`https://imaging-plaza.github.io/git-metadata-extractor/`. The repository prefix
is part of every URL; `/docs/` here does not mean the organization's domain root.
The `stable` alias exists only after a release has been published.

## Preview the complete site

Install the `docs` extra in your project environment, then run:

```bash
just docs-build
just docs-serve
```

Open `http://127.0.0.1:8000/`, which redirects to `/docs/`. This preview is a
single current build, so it has no release selector history. Rerun the recipe
after edits. `mkdocs serve` remains useful for working on reference pages alone,
with MkDocs live reload.

`scripts/docs/build_site.py` invokes the strict MkDocs build and assembles the
site. Source Markdown stays in `docs/`; the build changes public routes without
moving the source tree. The visual guide (`docs/guide/`) is a static page that
MkDocs copies into each version unchanged; the root and `/docs/` are redirects
that keep the query and fragment.

## GitHub Pages configuration

Use **Settings → Pages → Build and deployment → Source: GitHub Actions**.
The workflow is `.github/workflows/docs_pages.yml`. It uses GitHub's
[artifact publishing workflow](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages),
including the `github-pages` environment and `pages: write` / `id-token: write`
deployment permissions.

The `github-pages` environment must allow the `main` branch and `v*` tags.
Keep these deployment rules aligned with the workflow's permitted refs.

The old setting, `gh-pages` branch with `/docs` as its source folder, served
source Markdown instead of the versioned build. The new workflow uploads only
the assembled `site/` artifact. It does not publish the repository checkout.

PR CI tests the assembler and builds the complete site. Publishing runs on a
push to `main`, a `v*` tag, or a manual run on one of those refs. PR branches
cannot deploy through this workflow. PR #171 targets `develop`; merging there
alone does not publish the site. The change must reach `main` or a release tag.
Tags that predate this workflow retain their older workflow definition; the new
publisher applies to tags containing this configuration.

Main updates `dev` and `latest` and publishes the `pyproject.toml` version,
moving `stable` to it when the version is final (`X.Y.Z`). A push to `main` is
the release: the image workflow tags that commit `v<version>`, so the release
docs deploy with `main` rather than from the tag. Pages keeps one deployment per
commit, and a run on the release tag deploys the same commit again: Pages
reports success and keeps serving the earlier artifact (observed with `v4.0.0`).

A run on a tag rebuilds that version in the archive and updates `stable`. When
the tag's commit has already been deployed, which every release commit has, the
site shows the rebuild from the next deployment of a different commit.
Concurrent publications are serialized to protect the version archive.

## Versions and manual publication

[Mike](https://github.com/jimporter/mike) keeps the reference versions in the
`gh-pages` Git branch. The assembler exports only versions listed in
`versions.json`, puts them under `site/docs/`, and materializes aliases as real
directories. Unrelated files already on `gh-pages` are excluded. This also
avoids symbolic links in the Pages artifact.

The `/docs/` entry point chooses `latest`, then `stable`, then the first
available version, and the site root goes straight to the same version. The
old `docs-set-default` recipe is retired: setting a redirect at the archive
branch root does not control the published root. Use explicit version links
when a release must be pinned.

```bash
just docs-version-list
just docs-deploy-dev                 # dispatch on main
just docs-deploy-release 3.1.0        # rebuild v3.1.0 in the archive (see above)
```

Publication recipes require an authenticated `gh` CLI and permission to run
the workflow. They dispatch GitHub Actions rather than directly pushing a
partial site. The workflow validates the build before persisting new versions
and uploading the Pages artifact. No deployment occurs during a local build.
