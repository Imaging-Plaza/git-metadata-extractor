from __future__ import annotations

import asyncio
import contextvars
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, Callable

from git_metadata_extractor.agents.rule_based._repo_signals import (
    detect_has_ci,
    extract_registry_coords,
    parse_badges,
    parse_crates_name,
    parse_go_module,
    parse_maven_coords,
    parse_npm_name,
    parse_pypi_name,
    repo_url_matches,
)
from git_metadata_extractor.observation.run_report import record_stage_outcome
from git_metadata_extractor.parsers.project_citations import project_citations
from git_metadata_extractor.pipeline.stages.models import ContextBundle


def should_expand_owned_repos() -> bool:
    """Whether user/organization flows run the full per-repo pipeline
    (gimie context gather + materialisation) on each owned repo.

    When False (default), owned repos are kept only as `pulse:owns`
    `@id` references: context gather skips the per-repo gimie pass and
    the orchestrator skips materialisation. An org or prolific user can
    own 50-200 repos and gimie on each costs minutes of wall time. Set
    `V2_EXPAND_OWNED_REPOS=true` to restore eager expansion.

    Single source of truth for the flag — the orchestrator imports this
    so context gather and materialisation never disagree.
    """
    raw = (os.getenv("V2_EXPAND_OWNED_REPOS") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


# `_clean_readme_for_llm`: a *light* cleaner that removes only the
# high-noise / low-signal portions of a GitHub README so downstream LLM
# prompts + RAG queries don't waste tokens on badge/image/HTML soup.
#
# Unlike `concept_tagging._strip_markdown` (which removes headers,
# lists, code fences, etc. for pure-text embedding), this cleaner KEEPS
# markdown structure that a model can use to understand the document:
# headers, bullet lists, code blocks, bold/italic. It only strips:
#
#   - HTML tags entirely (drops `<img>`, `<div>`, `<center>`, `<a>` etc.)
#   - Markdown images `![alt](url)` (badges, logo banners)
#   - Markdown badge-link constructs `[![alt](badge)](link)` collapsed
#   - Bare URLs that are sitting on their own line (badge URLs)
#
# Observed savings on `deeplabcut/deeplabcut`: README first 1000 chars
# go from "~95% `<img>` markup" → "actual prose". Helps every LLM
# agent that injects `readme_content` into its prompt.
_HTML_TAG_RE = re.compile(r"<[^>]+>", re.DOTALL)
_MD_BADGE_LINK_RE = re.compile(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)")
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LONE_URL_LINE_RE = re.compile(r"^\s*https?://\S+\s*$", re.MULTILINE)
_BLANK_LINE_RUN_RE = re.compile(r"\n{3,}")


def _clean_readme_for_llm(text: str | None) -> str:
    """Strip noisy badge/image/HTML markup but keep markdown structure.

    Idempotent — running on already-cleaned text is a near no-op (the
    second pass finds nothing to remove).
    """
    if not isinstance(text, str) or not text:
        return text or ""
    cleaned = _MD_BADGE_LINK_RE.sub("", text)
    cleaned = _MD_IMAGE_RE.sub("", cleaned)
    cleaned = _HTML_TAG_RE.sub("", cleaned)
    cleaned = _LONE_URL_LINE_RE.sub("", cleaned)
    # Collapse the cascade of blank lines that the removals leave behind.
    cleaned = _BLANK_LINE_RUN_RE.sub("\n\n", cleaned)
    return cleaned.strip()

if TYPE_CHECKING:
    from git_metadata_extractor.agents.models import ProviderSet
    from git_metadata_extractor.providers.contributors import ContributorLookup
    from git_metadata_extractor.providers.detection.models import GitHubURLClassification

logger = logging.getLogger(__name__)

_BOOKENDS_TOP_N_DEFAULT = 50
_BOOKENDS_WORKERS_DEFAULT = 4
#: Pause before asking again for the lookups GitHub answered without a total.
_BOOKENDS_RETRY_PAUSE_SECONDS = 1.0


def _record_contributor_coverage(
    full_name: str, lookup: ContributorLookup, warnings: list[str],
) -> dict[str, Any]:
    coverage = lookup.coverage
    if coverage.status in {"partial", "unavailable"}:
        source = coverage.source
        if coverage.scope == "recent_commit_authors":
            source = f"a recent commit sample via {source} ({coverage.pages_fetched} page(s) fetched)"
        warnings.append(
            f"Contributor coverage {coverage.status} for {full_name}: "
            f"{coverage.reason}; {coverage.returned_count} linked account(s) retrieved "
            f"from {source} after {coverage.fallback_reason}. "
            "Contributor and contribution output is incomplete.",
        )
        record_stage_outcome("partial", reason=f"contributors_{coverage.status}")
    return coverage.model_dump()


def _fork_parent(repository_metadata: dict[str, Any]) -> str | None:
    """The `owner/repo` a fork was made from: its parent, else its network root."""
    if not repository_metadata.get("fork"):
        return None
    for key in ("parent", "source"):
        node = repository_metadata.get(key)
        if not isinstance(node, dict):
            continue
        # GIMIE's fork target, the network root's fallback, is a full URL.
        for value in (node.get("full_name"), node.get("html_url")):
            if not isinstance(value, str):
                continue
            name = value.strip().removeprefix("https://github.com/").strip("/")
            if name.count("/") == 1:
                return name
    return None


def _without_upstream_contributors(
    full_name: str,
    repository_metadata: dict[str, Any],
    lookup: ContributorLookup,
    providers: ProviderSet,
) -> ContributorLookup:
    """A fork's contributors, less the people its parent already lists.

    GitHub lists everyone whose commits a fork's default branch holds, so a fork
    repeats its parent's contributors. Decision D2 (2026-12-21) keeps only those
    who worked on the fork itself, read as: listed by the fork, not by the
    parent. The parent's list is capped too, so this is approximate: someone who
    committed to both is dropped, and an upstream contributor past the parent's
    cut-off is kept. When the parent's list cannot be read the fork records no
    contributors rather than its parent's, with coverage `unavailable`.
    """
    parent = _fork_parent(repository_metadata)
    if parent is None or not lookup.contributors:
        return lookup
    try:
        upstream = providers.github.get_contributors_with_coverage(parent)
    except Exception as exc:  # noqa: BLE001 — degrade to no contributors, below
        logger.warning(
            "Contributors of %s, parent of fork %s, failed: %s",
            parent,
            full_name,
            exc,
        )
        upstream = None
    if upstream is None or not upstream.fetched:
        coverage = lookup.coverage.model_copy(
            update={
                "status": "unavailable",
                "reason": "fork_parent_contributors_unavailable",
                "fork_of": parent,
                "upstream_excluded": len(lookup.contributors),
            },
        )
        return lookup.model_copy(update={"contributors": [], "coverage": coverage})
    upstream_logins = {
        str(row.get("login") or "").lower() for row in upstream.contributors
    }
    own = [
        row
        for row in lookup.contributors
        if str(row.get("login") or "").lower() not in upstream_logins
    ]
    coverage = lookup.coverage.model_copy(
        update={
            "fork_of": parent,
            "upstream_excluded": len(lookup.contributors) - len(own),
        },
    )
    return lookup.model_copy(update={"contributors": own, "coverage": coverage})


def _resolve_bookends_top_n() -> int:
    """How many contributors get a `get_commit_bookends` lookup.

    The cap applies to the first N retrieved accounts. GitHub orders the
    contributors endpoint by descending commit count, while a recent commit
    sample follows commit recency. Each contributor costs up to 2 GitHub API
    calls (cached for `V2_PROVIDER_CACHE_TTL_DAYS`); without the cap a
    repo with 4 000 contributors burns through the 5 000/h auth quota
    on a single extraction.

    `0` (or negative) disables the enrichment entirely.
    """
    raw = os.getenv("V2_CONTRIBUTOR_BOOKENDS_TOP_N")
    if raw is None or raw.strip() == "":
        return _BOOKENDS_TOP_N_DEFAULT
    try:
        return int(raw)
    except ValueError:
        logger.warning(
            "Invalid V2_CONTRIBUTOR_BOOKENDS_TOP_N=%r; falling back to %d",
            raw,
            _BOOKENDS_TOP_N_DEFAULT,
        )
        return _BOOKENDS_TOP_N_DEFAULT


def _resolve_bookends_workers() -> int:
    """How many commit-bookend lookups run at once.

    Each lookup is two GitHub requests, and one at a time they took a median
    of 32 s per repository over 100 repositories (140 s for torvalds/linux),
    all before any person work starts. The request count does not change.
    `1` restores one lookup at a time.
    """
    raw = os.getenv("V2_CONTRIBUTOR_BOOKENDS_WORKERS")
    if raw is None or raw.strip() == "":
        return _BOOKENDS_WORKERS_DEFAULT
    try:
        return max(1, int(raw))
    except ValueError:
        logger.warning(
            "Invalid V2_CONTRIBUTOR_BOOKENDS_WORKERS=%r; falling back to %d",
            raw,
            _BOOKENDS_WORKERS_DEFAULT,
        )
        return _BOOKENDS_WORKERS_DEFAULT


class RequiredProviderUnavailableError(RuntimeError):
    """Raised when a required provider call fails for the current extract mode."""

    def __init__(self, *, provider: str, operation: str, cause: Exception) -> None:
        self.provider = provider
        self.operation = operation
        self.cause = cause
        super().__init__(
            f"Required provider '{provider}' failed during {operation}: {cause}",
        )


def _first_non_empty_string(*candidates: Any) -> str | None:
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


#: Bookend lookup key -> contributor field, for the string-valued facts.
_BOOKEND_FIELDS = (
    ("first_date", "firstContributionDate"),
    ("last_date", "lastContributionDate"),
    ("author_name", "gitAuthorName"),
)


def _copy_bookends(contributor: dict[str, Any], bookends: dict[str, Any]) -> None:
    """Fill the contributor's empty fields from one commit-bookend lookup."""
    for key, field in _BOOKEND_FIELDS:
        value = bookends.get(key)
        if isinstance(value, str) and value and not contributor.get(field):
            contributor[field] = value
    count = bookends.get("count")
    if isinstance(count, int) and count > 0 and not contributor.get("contributions"):
        contributor["contributions"] = count


def _lookup_bookends(
    fetcher: Callable[[str, str], Any],
    full_name: str,
    logins: list[str],
) -> list[Any]:
    """One commit-bookend lookup per login, in order, a few at a time."""

    def _lookup(login: str) -> Any:
        try:
            return fetcher(full_name, login)
        except Exception:  # noqa: BLE001
            return None

    workers = min(_resolve_bookends_workers(), len(logins))
    if workers <= 1:
        return [_lookup(login) for login in logins]
    # Each task gets its own copy of the request's ContextVars (request id,
    # query log, cache refresh); the caller applies the results in order.
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(contextvars.copy_context().run, _lookup, login)
            for login in logins
        ]
        return [future.result() for future in futures]


def _uncounted(bookends: Any) -> bool:
    """A lookup that found the latest commit but whose total GitHub left out."""
    return (
        isinstance(bookends, dict)
        and bookends.get("count") is None
        and bool(bookends.get("last_date"))
    )


def _ask_again_for_totals(
    fetcher: Callable[[str, str], Any],
    full_name: str,
    logins: list[str],
    results: list[Any],
) -> None:
    """Ask once more for the lookups GitHub answered without a total.

    GitHub usually has the total a moment later. For a very large repository
    it never does, and one more request each is the cost.
    """
    retry = [index for index, bookends in enumerate(results) if _uncounted(bookends)]
    if not retry:
        return
    time.sleep(_BOOKENDS_RETRY_PAUSE_SECONDS)
    again = _lookup_bookends(fetcher, full_name, [logins[i] for i in retry])
    for index, bookends in zip(retry, again, strict=True):
        if isinstance(bookends, dict) and not _uncounted(bookends):
            results[index] = bookends


def _enrich_contributors_with_commit_bookends(
    full_name: str,
    contributors: list[dict[str, Any]],
    providers: ProviderSet,
) -> str | None:
    """Populate `firstContributionDate` / `lastContributionDate` /
    `contributions` / `gitAuthorName` on each contributor in place.

    Uses ``GitHubProvider.get_commit_bookends`` (cached, two API calls
    per contributor), `V2_CONTRIBUTOR_BOOKENDS_WORKERS` at a time (default
    4). Failures degrade silently — the contribution
    agent simply sees `None` for those fields. A lookup GitHub answered
    without a commit total is asked again once, after the others; one
    still without it keeps its latest date and name, and the returned
    warning says how many first dates are unknown.

    Capped to the first N retrieved contributors (`V2_CONTRIBUTOR_BOOKENDS_TOP_N`,
    default 50) to keep jumbo repos within the GitHub auth quota. The
    contributors endpoint orders by commit count; a recent commit sample does
    not establish that ordering. Returns a warning
    string when the cap dropped at least one contributor or a total stayed
    unknown, otherwise `None`.
    """
    if not contributors or providers.github is None:
        return None
    fetcher = getattr(providers.github, "get_commit_bookends", None)
    if not callable(fetcher):
        return None

    top_n = _resolve_bookends_top_n()
    if top_n <= 0:
        return None

    targets = [
        (contributor, contributor["login"])
        for contributor in contributors[:top_n]
        if isinstance(contributor, dict)
        and isinstance(contributor.get("login"), str)
        and contributor["login"]
    ]

    logins = [login for _, login in targets]
    results = _lookup_bookends(fetcher, full_name, logins)
    _ask_again_for_totals(fetcher, full_name, logins, results)
    for (contributor, _), bookends in zip(targets, results, strict=True):
        if isinstance(bookends, dict):
            _copy_bookends(contributor, bookends)

    messages: list[str] = []
    skipped = max(0, len(contributors) - top_n)
    if skipped > 0:
        messages.append(
            f"Commit-bookend enrichment capped at first {top_n} retrieved contributors "
            f"for {full_name}; {skipped} other contributor(s) left without "
            "first/last/contributions dates "
            "(adjust V2_CONTRIBUTOR_BOOKENDS_TOP_N to widen).",
        )
    uncounted = sum(1 for bookends in results if _uncounted(bookends))
    if uncounted:
        messages.append(
            f"GitHub gave no commit total for {uncounted} of {len(targets)} "
            f"contributor(s) of {full_name}; their first contribution dates "
            "are unknown.",
        )
    return " ".join(messages) or None


def _coerce_repositories(candidate: Any) -> list[str]:
    if not isinstance(candidate, list):
        return []
    repositories: list[str] = []
    for item in candidate:
        if isinstance(item, str) and item.strip():
            repositories.append(item.strip())
            continue
        if isinstance(item, dict):
            name = _first_non_empty_string(
                item.get("full_name"),
                item.get("name"),
                item.get("repository"),
            )
            if name:
                repositories.append(name)
    return repositories


def _coerce_members(candidate: Any) -> list[str]:
    if not isinstance(candidate, list):
        return []
    members: list[str] = []
    for item in candidate:
        if isinstance(item, str) and item.strip():
            members.append(item.strip())
            continue
        if isinstance(item, dict):
            login = _first_non_empty_string(item.get("login"), item.get("username"))
            if login:
                members.append(login)
    return members


def _coerce_repository_files(candidate: Any) -> list[dict[str, str]]:
    if isinstance(candidate, dict):
        rows: list[dict[str, str]] = []
        for path, content in candidate.items():
            if isinstance(path, str) and path.strip() and isinstance(content, str) and content.strip():
                rows.append({"path": path.strip(), "content": content.strip()})
        return rows

    if not isinstance(candidate, list):
        return []

    rows = []
    for item in candidate:
        if not isinstance(item, dict):
            continue
        path = _first_non_empty_string(item.get("path"), item.get("file_path"), item.get("name"))
        content = _first_non_empty_string(item.get("content"), item.get("text"), item.get("body"))
        if path and content:
            rows.append({"path": path, "content": content})
    return rows


def _normalize_owned_repo_full_name(owner: str, repo: str) -> str:
    if "/" in repo:
        return repo
    return f"{owner}/{repo}"


def _enrich_repository_metadata_with_registry_packages(  # noqa: C901, PLR0912, PLR0913, PLR0915
    *,
    full_name: str,
    aux_files: dict[str, Any] | None,
    repository_metadata: dict[str, Any],
    providers: ProviderSet,
    warnings: list[str],
    readme: str | None = None,
) -> None:
    """Discover the repo's published packages and store them on
    *repository_metadata* in place.

    Parses README badges into ``repository_metadata["badges"]`` (when any),
    then discovers packages across npm / PyPI / conda / crates.io / RubyGems:

    * npm / PyPI: manifest name (``package.json`` / ``pyproject.toml`` /
      ``setup.cfg``), falling back to badge coordinates when no manifest name.
    * conda: badge coordinates only (no repo manifest).
    * crates.io: ``cargo.toml`` ``[package].name``, else badge coordinates.
    * RubyGems: badge coordinates only (no gemspec is fetched).

    Stored as ``{npm,pypi,conda,crates,rubygems}_package``.

    Gated on ``providers.package_registry`` being available; best-effort
    (failures append a warning and never break the pipeline). Link policy
    per package:

    * registry's ``repository_url`` present AND back-references this repo →
      store with ``link="verified"``.
    * registry's ``repository_url`` present but points elsewhere → DROP
      (almost certainly a name collision with a different project's package).
    * registry's ``repository_url`` absent → store with ``link="name_only"``
      (name match only; weaker but still useful signal).

    Badge parsing runs even when ``package_registry`` is None (badges are a
    README-derived signal, not a registry call).
    """
    badges = parse_badges(readme)
    if badges:
        repository_metadata["badges"] = badges
    coords = extract_registry_coords(badges)

    registry = getattr(providers, "package_registry", None)
    if registry is None:
        return

    def _link_and_store(pkg: dict[str, Any] | None, *, key: str) -> None:
        if not isinstance(pkg, dict):
            return
        repository_url = pkg.get("repository_url")
        if isinstance(repository_url, str) and repository_url.strip():
            if repo_url_matches(repository_url, full_name):
                pkg["link"] = "verified"
            else:
                # Back-reference points at a different repo — name collision.
                return
        else:
            pkg["link"] = "name_only"
        repository_metadata[key] = pkg

    try:
        npm_name = parse_npm_name(aux_files) or coords.get("npm")
        if npm_name:
            _link_and_store(registry.get_npm_package(npm_name), key="npm_package")
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"npm package lookup failed for {full_name}: {exc}",
        )
    try:
        pypi_name = parse_pypi_name(aux_files) or coords.get("pypi")
        if pypi_name:
            _link_and_store(registry.get_pypi_package(pypi_name), key="pypi_package")
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"PyPI package lookup failed for {full_name}: {exc}",
        )
    try:
        conda_coord = coords.get("conda")
        if conda_coord:
            channel, conda_name = conda_coord
            _link_and_store(
                registry.get_conda_package(channel, conda_name),
                key="conda_package",
            )
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"conda package lookup failed for {full_name}: {exc}",
        )
    try:
        crates_name = parse_crates_name(aux_files) or coords.get("crates")
        if crates_name:
            _link_and_store(
                registry.get_crates_package(crates_name), key="crates_package",
            )
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"crates package lookup failed for {full_name}: {exc}",
        )
    try:
        rubygems_name = coords.get("rubygems")
        if rubygems_name:
            _link_and_store(
                registry.get_rubygems_package(rubygems_name),
                key="rubygems_package",
            )
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"RubyGems package lookup failed for {full_name}: {exc}",
        )
    try:
        go_module = parse_go_module(aux_files)
        if go_module and hasattr(registry, "get_go_module"):
            _link_and_store(
                registry.get_go_module(go_module), key="go_module",
            )
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"Go module lookup failed for {full_name}: {exc}",
        )
    try:
        # Maven Central exposes no repo URL via Solr, so the link is decided by
        # the discovery source: coords from the repo's own pom.xml are a strong
        # self-reference (verified); coords from a badge are name_only.
        from_manifest = parse_maven_coords(aux_files)
        maven_coord = from_manifest or coords.get("maven")
        if maven_coord and hasattr(registry, "get_maven_package"):
            group_id, artifact_id = maven_coord
            maven_pkg = registry.get_maven_package(group_id, artifact_id)
            if isinstance(maven_pkg, dict):
                maven_pkg["link"] = "verified" if from_manifest else "name_only"
                repository_metadata["maven_package"] = maven_pkg
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"Maven package lookup failed for {full_name}: {exc}",
        )
    try:
        nuget_name = coords.get("nuget")
        if nuget_name and hasattr(registry, "get_nuget_package"):
            _link_and_store(
                registry.get_nuget_package(nuget_name), key="nuget_package",
            )
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"NuGet package lookup failed for {full_name}: {exc}",
        )


def _optional_repository_context(
    *,
    full_name: str,
    providers: ProviderSet,
    warnings: list[str],
) -> dict[str, Any] | None:
    try:
        repository_metadata = providers.github.get_repository(full_name)
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"Repository metadata lookup failed for {full_name}: {exc}",
        )
        return None

    try:
        lookup = _without_upstream_contributors(
            full_name,
            repository_metadata,
            providers.github.get_contributors_with_coverage(full_name),
            providers,
        )
        contributors = lookup.contributors
        contributor_coverage = _record_contributor_coverage(full_name, lookup, warnings)
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"Repository contributors lookup failed for {full_name}: {exc}",
        )
        contributors = []
        contributor_coverage = {"status": "unavailable", "reason": "provider_exception"}
        record_stage_outcome("partial", reason="contributors_unavailable")
    else:
        cap_warning = _enrich_contributors_with_commit_bookends(
            full_name, contributors, providers,
        )
        if cap_warning:
            warnings.append(cap_warning)

    try:
        languages = providers.github.get_languages(full_name)
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"Repository languages lookup failed for {full_name}: {exc}",
        )
        languages = {}

    # Prefer the dedicated REST README fetch; the gimie JSON-LD that
    # populates `repository_metadata` does NOT include the README body,
    # only `schema:description` (the repo's short tagline). Without this
    # call the LLM refiners were running on a ~138-byte tagline thinking
    # it was the README. Fall back to legacy metadata keys / description
    # only when the dedicated fetch comes back empty.
    readme_from_provider = ""
    try:
        readme_from_provider = providers.github.get_repository_readme(full_name)
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"Repository README fetch failed for {full_name}: {exc}",
        )
    readme_content = _first_non_empty_string(
        readme_from_provider,
        repository_metadata.get("readme"),
        repository_metadata.get("readme_content"),
        repository_metadata.get("README"),
        repository_metadata.get("description"),
    )
    # Citation links are source facts: HTML hrefs and standalone URLs vanish
    # during prompt cleaning. Parse the untouched text when aux files arrive.
    citation_readme = readme_content
    if not readme_content:
        warnings.append(f"Repository README content is not available for {full_name}")
        readme_content = ""
    else:
        # Light clean once at the source so every downstream consumer
        # (5 LLM agents + the RAG discipline tagger + concept_tagging)
        # gets noise-free README without each call site having to
        # re-strip. Keeps headers/lists/code intact.
        readme_content = _clean_readme_for_llm(readme_content)

    gimie_jsonld: dict[str, Any] = {}
    try:
        fetched_jsonld = providers.github.get_repository_jsonld(full_name)
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"Repository GIMIE JSON-LD lookup failed for {full_name}: {exc}",
        )
    else:
        if isinstance(fetched_jsonld, dict):
            gimie_jsonld = fetched_jsonld

    # Auxiliary attribution / governance files at the repo root.
    # `get_repository_aux_files` lists the root directory once, then
    # raw-fetches only the curated filenames that exist. Gives the LLM
    # refiners (rescue + discovery) signal the README alone doesn't
    # carry — AUTHORS, NOTICE.yml, CITATION.cff, pyproject.toml etc.
    aux_files: dict[str, str] = {}
    try:
        aux_files = providers.github.get_repository_aux_files(full_name)
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"Repository aux-files lookup failed for {full_name}: {exc}",
        )

    # Releases + published container (Docker) images. Both ride along in
    # `metadata` so the repository agent can surface them as `_releases`
    # / `_container_images` internal fields (the ontology has no
    # predicate for them yet). Best-effort, like aux_files: container
    # images need the `read:packages` scope and degrade to [] without it.
    try:
        releases = providers.github.get_repository_releases(full_name)
        if isinstance(releases, list) and releases:
            repository_metadata["releases"] = releases
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"Repository releases lookup failed for {full_name}: {exc}",
        )
    try:
        container_images = providers.github.get_repository_container_images(full_name)
        if isinstance(container_images, list) and container_images:
            repository_metadata["container_images"] = container_images
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"Repository container-images lookup failed for {full_name}: {exc}",
        )
    try:
        profile = providers.github.get_repository_community_profile(full_name)
        if isinstance(profile, dict):
            repository_metadata["community_profile"] = profile
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"Repository community-profile lookup failed for {full_name}: {exc}",
        )
    try:
        tags = providers.github.get_repository_tags(full_name)
        if isinstance(tags, list) and tags:
            repository_metadata["git_tags"] = tags
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"Repository tags lookup failed for {full_name}: {exc}",
        )
    try:
        compose_files = providers.github.get_repository_compose_files(full_name)
        if isinstance(compose_files, list) and compose_files:
            repository_metadata["compose_files"] = compose_files
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"Repository compose-files lookup failed for {full_name}: {exc}",
        )

    # CI detection — list the repo root once and check for known CI
    # indicator files / directories. Best-effort: None on failure so the
    # pipeline never breaks over a missing listing.
    try:
        root_entries = providers.github.get_repository_root_entries(full_name)
        repository_metadata["has_ci"] = detect_has_ci(root_entries)
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            f"Repository root-listing (has_ci) failed for {full_name}: {exc}",
        )

    # Published packages (npm / PyPI / conda / crates / RubyGems) + README
    # badges — discovered from the manifest name / badge coordinates +
    # public-registry back-reference. Best-effort. Badge parsing needs the
    # RAW README (the cleaned `readme_content` has had badges stripped).
    _enrich_repository_metadata_with_registry_packages(
        full_name=full_name,
        aux_files=aux_files,
        repository_metadata=repository_metadata,
        providers=providers,
        warnings=warnings,
        readme=readme_from_provider,
    )

    return {
        "full_name": full_name,
        "metadata": repository_metadata,
        "readme_content": readme_content,
        "project_citations": project_citations(citation_readme, aux_files),
        "contributors": contributors,
        "contributor_coverage": contributor_coverage,
        "languages": languages,
        "gimie_jsonld": gimie_jsonld,
        "aux_files": aux_files,
        "repository_files": _coerce_repository_files(
            repository_metadata.get("repository_files") or repository_metadata.get("files"),
        ),
    }


def _normalize_detected_type(detected_type: str | Any) -> str:
    if hasattr(detected_type, "value"):
        return str(detected_type.value)
    return str(detected_type)


async def gather_context(  # noqa: C901, PLR0915
    detected_type: str,
    url_info: GitHubURLClassification,
    providers: ProviderSet,
) -> ContextBundle:
    """Collect upstream provider context before agent execution."""
    normalized_type = _normalize_detected_type(detected_type)
    warnings: list[str] = []
    context: dict[str, Any] = {}

    if normalized_type == "repository":
        full_name = f"{url_info.owner}/{url_info.repo or ''}".rstrip("/")

        repository_metadata: dict[str, Any] = {}
        contributors: list[dict[str, Any]] = []
        languages: dict[str, int] = {}

        try:
            repository_metadata = await asyncio.to_thread(providers.github.get_repository, full_name)
        except Exception as exc:  # noqa: BLE001
            raise RequiredProviderUnavailableError(
                provider="github",
                operation="repository metadata lookup",
                cause=exc,
            ) from exc

        try:
            lookup = await asyncio.to_thread(providers.github.get_contributors_with_coverage, full_name)
        except Exception as exc:  # noqa: BLE001
            raise RequiredProviderUnavailableError(
                provider="github",
                operation="repository contributors lookup",
                cause=exc,
            ) from exc
        lookup = await asyncio.to_thread(
            _without_upstream_contributors,
            full_name,
            repository_metadata,
            lookup,
            providers,
        )
        contributors = lookup.contributors

        contributor_coverage = _record_contributor_coverage(full_name, lookup, warnings)
        cap_warning = await asyncio.to_thread(
            _enrich_contributors_with_commit_bookends,
            full_name, contributors, providers,
        )
        if cap_warning:
            warnings.append(cap_warning)

        try:
            languages = await asyncio.to_thread(providers.github.get_languages, full_name)
        except Exception as exc:  # noqa: BLE001
            raise RequiredProviderUnavailableError(
                provider="github",
                operation="repository languages lookup",
                cause=exc,
            ) from exc

        readme_from_provider = ""
        try:
            readme_from_provider = await asyncio.to_thread(providers.github.get_repository_readme, full_name)
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                f"Repository README fetch failed for {full_name}: {exc}",
            )
        readme_content = _first_non_empty_string(
            readme_from_provider,
            repository_metadata.get("readme"),
            repository_metadata.get("readme_content"),
            repository_metadata.get("README"),
            repository_metadata.get("description"),
        )
        # Preserve citation evidence before the prompt cleaner strips links.
        citation_readme = readme_content
        if not readme_content:
            warnings.append("Repository README content is not available")
            readme_content = ""
        else:
            readme_content = _clean_readme_for_llm(readme_content)

        gimie_jsonld = await asyncio.to_thread(providers.github.get_repository_jsonld, full_name)

        try:
            aux_files = await asyncio.to_thread(providers.github.get_repository_aux_files, full_name)
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                f"Repository aux-files lookup failed for {full_name}: {exc}",
            )
            aux_files = {}

        # Releases + container images (best-effort; same as
        # _optional_repository_context above).
        try:
            releases = await asyncio.to_thread(providers.github.get_repository_releases, full_name)
            if isinstance(releases, list) and releases:
                repository_metadata["releases"] = releases
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                f"Repository releases lookup failed for {full_name}: {exc}",
            )
        try:
            container_images = await asyncio.to_thread(providers.github.get_repository_container_images, full_name)
            if isinstance(container_images, list) and container_images:
                repository_metadata["container_images"] = container_images
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                f"Repository container-images lookup failed for {full_name}: {exc}",
            )
        try:
            profile = await asyncio.to_thread(providers.github.get_repository_community_profile, full_name)
            if isinstance(profile, dict):
                repository_metadata["community_profile"] = profile
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                f"Repository community-profile lookup failed for {full_name}: {exc}",
            )
        try:
            tags = await asyncio.to_thread(providers.github.get_repository_tags, full_name)
            if isinstance(tags, list) and tags:
                repository_metadata["git_tags"] = tags
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                f"Repository tags lookup failed for {full_name}: {exc}",
            )
        try:
            compose_files = await asyncio.to_thread(providers.github.get_repository_compose_files, full_name)
            if isinstance(compose_files, list) and compose_files:
                repository_metadata["compose_files"] = compose_files
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                f"Repository compose-files lookup failed for {full_name}: {exc}",
            )

        # CI detection (best-effort; None on provider failure).
        try:
            root_entries = await asyncio.to_thread(providers.github.get_repository_root_entries, full_name)
            repository_metadata["has_ci"] = detect_has_ci(root_entries)
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                f"Repository root-listing (has_ci) failed for {full_name}: {exc}",
            )

        # Published packages + README badges (best-effort; same as
        # _optional_repository_context above). Pass the RAW README so badge
        # parsing sees the un-stripped `![..](..)` constructs.
        _enrich_repository_metadata_with_registry_packages(
            full_name=full_name,
            aux_files=aux_files,
            repository_metadata=repository_metadata,
            providers=providers,
            warnings=warnings,
            readme=readme_from_provider,
        )

        context["repository"] = {
            "full_name": full_name,
            "metadata": repository_metadata,
            "readme_content": readme_content,
            "project_citations": project_citations(citation_readme, aux_files),
            "contributors": contributors,
            "contributor_coverage": contributor_coverage,
            "languages": languages,
            "gimie_jsonld": gimie_jsonld,
            "aux_files": aux_files,
            "repository_files": _coerce_repository_files(
                repository_metadata.get("repository_files") or repository_metadata.get("files"),
            ),
        }
        return ContextBundle(
            detected_type=normalized_type,
            context=context,
            warnings=warnings,
        )

    if normalized_type == "user":
        username = url_info.owner
        user_profile: dict[str, Any] = {}

        try:
            user_profile = await asyncio.to_thread(providers.github.get_user, username)
        except Exception as exc:  # noqa: BLE001
            raise RequiredProviderUnavailableError(
                provider="github",
                operation="user profile lookup",
                cause=exc,
            ) from exc

        owned_repos = _coerce_repositories(
            user_profile.get("repositories")
            or user_profile.get("repos")
            or user_profile.get("owned_repos"),
        )
        # Per-repo gimie context is gated by V2_EXPAND_OWNED_REPOS. When
        # off (default) the owned repos survive only as `pulse:owns`
        # references — skipping the gimie pass here is what actually
        # avoids the 30+ sequential sub-extractions on a prolific user.
        repository_contexts: dict[str, dict[str, Any]] = {}
        if should_expand_owned_repos():
            for repo in owned_repos:
                full_name = _normalize_owned_repo_full_name(username, repo)
                repository_context = await asyncio.to_thread(
                    _optional_repository_context,
                    full_name=full_name,
                    providers=providers,
                    warnings=warnings,
                )
                if isinstance(repository_context, dict):
                    repository_contexts[full_name] = repository_context
        orcid_id = _first_non_empty_string(
            user_profile.get("orcid"),
            user_profile.get("orcid_id"),
            user_profile.get("orcidIdentifier"),
        )

        orcid_data: dict[str, Any] | None = None
        if providers.orcid and orcid_id:
            try:
                orcid_data = await asyncio.to_thread(
                    providers.orcid.get_person_by_orcid, orcid_id,
                )
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"ORCID lookup failed: {exc}")
        else:
            warnings.append("ORCID data unavailable for this user")

        context["user"] = {
            "username": username,
            "profile": user_profile,
            "owned_repos": owned_repos,
            "repository_contexts": repository_contexts,
            "orcid_data": orcid_data,
        }
        return ContextBundle(
            detected_type=normalized_type,
            context=context,
            warnings=warnings,
        )

    if normalized_type == "organization":
        organization_name = url_info.owner
        organization_profile: dict[str, Any] = {}

        try:
            organization_profile = await asyncio.to_thread(
                providers.github.get_organization, organization_name,
            )
        except Exception as exc:  # noqa: BLE001
            raise RequiredProviderUnavailableError(
                provider="github",
                operation="organization profile lookup",
                cause=exc,
            ) from exc

        member_list = _coerce_members(organization_profile.get("members"))
        owned_repos = _coerce_repositories(
            organization_profile.get("repositories")
            or organization_profile.get("repos"),
        )
        # Gated by V2_EXPAND_OWNED_REPOS — see the user branch above.
        repository_contexts: dict[str, dict[str, Any]] = {}
        if should_expand_owned_repos():
            for repo in owned_repos:
                full_name = _normalize_owned_repo_full_name(organization_name, repo)
                repository_context = await asyncio.to_thread(
                    _optional_repository_context,
                    full_name=full_name,
                    providers=providers,
                    warnings=warnings,
                )
                if isinstance(repository_context, dict):
                    repository_contexts[full_name] = repository_context

        context["organization"] = {
            "org_name": organization_name,
            "profile": organization_profile,
            "members": member_list,
            "owned_repos": owned_repos,
            "repository_contexts": repository_contexts,
        }
        return ContextBundle(
            detected_type=normalized_type,
            context=context,
            warnings=warnings,
        )

    raise ValueError
