from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from copy import deepcopy
from typing import Any
from uuid import uuid4

from git_metadata_extractor.canonicalization import (
    resolve_article_id,
    resolve_organization_id,
    resolve_person_id,
    resolve_repository_id,
)
from git_metadata_extractor.canonicalization.github import github_account_iri
from git_metadata_extractor.canonicalization.string_utils import normalize_string, strip_accents
from git_metadata_extractor.pipeline.stages.models import AssembledOutput, ReconciledEntities
from git_metadata_extractor.pipeline.stages.privacy import anonymize_email

UUID_V4_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    flags=re.IGNORECASE,
)
INFOSCIENCE_UUID_PATTERN = re.compile(
    r"(?:entities/(?:person|orgunit|organization|publication)|core/items)/"
    r"([0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})",
    flags=re.IGNORECASE,
)
ORCID_PATTERN = re.compile(r"^\d{4}-\d{4}-\d{4}-\d{3}[0-9X]$", flags=re.IGNORECASE)
LOOKUP_SPLIT_PATTERN = re.compile(r"\s+(?:-|–|—|\||/)\s+|;|,")
PARENTHETICAL_PATTERN = re.compile(r"\s*\([^)]*\)")
ORG_ID_SOURCE_PRIORITY: dict[str, int] = {
    "pulse:ror": 4,
    "pulse:infoscienceOrganizationIdentifier": 3,
    "pulse:githubOrganizationHandle": 2,
    "uuid": 1,
}
DEBUG_SAMPLE_LIMIT = 10
ORGANIZATION_NAME_EQUIVALENCE_TOKENS: dict[str, str] = {
    "centre": "center",
    "centres": "centers",
}
GITHUB_ORG_BASE_URI = "https://github.com/"
GITHUB_HANDLE_PATTERN = re.compile(
    r"^[A-Za-z\d](?:[A-Za-z\d]|-(?=[A-Za-z\d])){0,38}$",
)


def _normalize_github_org_handle(value: Any, *, allow_plain_handle: bool = True) -> str | None:
    if not isinstance(value, str):
        return None
    github_handle = value.strip()
    if not github_handle:
        return None
    is_github_url = github_handle.lower().startswith(GITHUB_ORG_BASE_URI)
    if is_github_url:
        github_handle = github_handle[len(GITHUB_ORG_BASE_URI) :]
        github_handle = github_handle.split("/", maxsplit=1)[0]
    elif not allow_plain_handle:
        return None

    if github_handle.startswith("@"):
        github_handle = github_handle[1:]
    if not github_handle:
        return None
    if GITHUB_HANDLE_PATTERN.fullmatch(github_handle) is None:
        return None
    return github_handle


def _as_entity_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _dedupe_preserve_order(values: list[str]) -> list[str]:
    deduplicated: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value in seen:
            continue
        deduplicated.append(value)
        seen.add(value)
    return deduplicated


def _normalize_uuid_v4(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip().lower()
    if not candidate or not UUID_V4_PATTERN.match(candidate):
        return None
    return candidate


def _normalize_orcid_token(value: Any) -> str | None:
    """Return canonical ORCID URL via the shared helper. v3.0.0:
    every ORCID-bearing field on Person entities lands as
    `https://orcid.org/<bare>` URL form."""
    from git_metadata_extractor.canonicalization.orcid import orcid_iri

    return orcid_iri(value)


def _normalize_infoscience_uuid(value: Any) -> str | None:
    direct_uuid = _normalize_uuid_v4(value)
    if direct_uuid is not None:
        return direct_uuid
    if not isinstance(value, str):
        return None
    match = INFOSCIENCE_UUID_PATTERN.search(value.strip())
    if match is None:
        return None
    return _normalize_uuid_v4(match.group(1))


def normalize_person_identifiers(person: dict[str, Any]) -> None:
    identifiers = person.get("identifiers")
    if not isinstance(identifiers, dict):
        identifiers = {}

    from git_metadata_extractor.canonicalization.infoscience import infoscience_person_iri

    normalized_orcid = _normalize_orcid_token(
        identifiers.get("pulse:orcid") or person.get("pulse:orcidIdentifier"),
    )
    # v3.0.0: Infoscience IDs canonicalised to URL form via the shared
    # helper. The `_normalize_infoscience_uuid` helper extracted the
    # bare UUID; we now feed that into `infoscience_person_iri` to get
    # the canonical URL. The helper accepts URL input idempotently so
    # pre-canonicalized data passes through unchanged.
    raw_infoscience_id = (
        identifiers.get("pulse:infosciencePersonIdentifier")
        or person.get("pulse:infosciencePersonIdentifier")
    )
    bare_uuid = _normalize_infoscience_uuid(raw_infoscience_id)
    normalized_infoscience_id = (
        infoscience_person_iri(raw_infoscience_id)
        or infoscience_person_iri(bare_uuid)
    )
    from git_metadata_extractor.canonicalization.github import github_user_iri

    # v3.0.0: pulse:githubUsername is the canonical GitHub profile URL.
    raw_github = identifiers.get("pulse:githubUsername")
    if not isinstance(raw_github, str) or not raw_github:
        raw_github = person.get("pulse:githubUsername")
    github_username = github_user_iri(raw_github)

    uuid_value = _normalize_uuid_v4(identifiers.get("uuid"))
    if uuid_value is None:
        uuid_value = str(uuid4())

    person["identifiers"] = {
        "pulse:orcid": normalized_orcid,
        "pulse:infosciencePersonIdentifier": normalized_infoscience_id,
        "pulse:githubUsername": github_username,
        "uuid": uuid_value,
    }
    person["pulse:orcidIdentifier"] = normalized_orcid
    person["pulse:infosciencePersonIdentifier"] = normalized_infoscience_id
    person["pulse:githubUsername"] = github_username


def _normalize_repository_identifiers(repository: dict[str, Any]) -> None:
    """v3.0.0: promote bare GitHub repo handles to canonical URL form so
    persisted properties match the schema constraint, regardless of
    whether the agent or a legacy fixture supplied the value."""
    from git_metadata_extractor.canonicalization.github import github_repo_iri

    identifiers = repository.get("identifiers")
    if isinstance(identifiers, dict):
        raw = identifiers.get("pulse:githubRepositoryHandle")
        url = github_repo_iri(raw) if isinstance(raw, str) else None
        if url is not None:
            identifiers["pulse:githubRepositoryHandle"] = url

    top = repository.get("pulse:githubRepositoryHandle")
    top_url = github_repo_iri(top) if isinstance(top, str) else None
    if top_url is not None:
        repository["pulse:githubRepositoryHandle"] = top_url


def _normalize_article_identifiers(article: dict[str, Any]) -> None:
    """v3.0.0: promote bare DOI + bare Infoscience publication UUID to
    canonical URL form on persisted properties (both nested in
    `identifiers` and top-level mirrors). The Article `id` is set
    separately by the resolver."""
    from git_metadata_extractor.canonicalization.doi import doi_iri
    from git_metadata_extractor.canonicalization.infoscience import infoscience_article_iri

    identifiers = article.get("identifiers")
    if isinstance(identifiers, dict):
        raw_doi = identifiers.get("schema:identifier")
        doi_url = doi_iri(raw_doi) if isinstance(raw_doi, str) else None
        if doi_url is not None:
            identifiers["schema:identifier"] = doi_url
        raw_info = identifiers.get("pulse:infoscienceArticleIdentifier")
        info_url = infoscience_article_iri(raw_info) if isinstance(raw_info, str) else None
        if info_url is not None:
            identifiers["pulse:infoscienceArticleIdentifier"] = info_url

    top_doi = article.get("schema:identifier")
    top_doi_url = doi_iri(top_doi) if isinstance(top_doi, str) else None
    if top_doi_url is not None:
        article["schema:identifier"] = top_doi_url
    top_info = article.get("pulse:infoscienceArticleIdentifier")
    top_info_url = infoscience_article_iri(top_info) if isinstance(top_info, str) else None
    if top_info_url is not None:
        article["pulse:infoscienceArticleIdentifier"] = top_info_url


def normalize_organization_identifiers(organization: dict[str, Any]) -> None:
    """Normalize accepted identity facts for reconciliation and later producers.

    Mirror ROR into the strict contract's ``schema:identifier`` and retain a
    server UUID even when a stronger identifier is canonical. This performs
    syntax normalization, not candidate identity matching.
    """
    identifiers = organization.get("identifiers")
    normalized_identifiers = (
        deepcopy(identifiers)
        if isinstance(identifiers, dict)
        else {}
    )
    normalized_ror: str | None = None
    raw_ror = (
        normalized_identifiers.get("pulse:ror")
        or organization.get("pulse:ror")
        or organization.get("schema:identifier")
    )
    if isinstance(raw_ror, str) and raw_ror.strip():
        ror_candidate = raw_ror.strip()
        if ror_candidate.lower().startswith("https://ror.org/"):
            ror_candidate = ror_candidate.rsplit("/", maxsplit=1)[-1]
        ror_token = ror_candidate.lower()
        if re.fullmatch(r"[0-9a-z]{9}", ror_token):
            normalized_ror = f"https://ror.org/{ror_token}"

    from git_metadata_extractor.canonicalization.infoscience import infoscience_org_iri

    raw_org_infoscience = (
        normalized_identifiers.get("pulse:infoscienceOrganizationIdentifier")
        or organization.get("pulse:infoscienceOrganizationIdentifier")
    )
    bare_org_uuid = _normalize_infoscience_uuid(raw_org_infoscience)
    normalized_infoscience_id = (
        infoscience_org_iri(raw_org_infoscience)
        or infoscience_org_iri(bare_org_uuid)
    )
    normalized_github_handle: str | None = None
    for candidate in (
        normalized_identifiers.get("pulse:githubOrganizationHandle"),
        organization.get("pulse:githubOrganizationHandle"),
    ):
        normalized_candidate = _normalize_github_org_handle(
            candidate,
            allow_plain_handle=True,
        )
        if isinstance(normalized_candidate, str):
            normalized_github_handle = normalized_candidate
            break

    if normalized_github_handle is None:
        for candidate in (
            organization.get("id"),
            organization.get("schema:url"),
        ):
            normalized_candidate = _normalize_github_org_handle(
                candidate,
                allow_plain_handle=False,
            )
            if isinstance(normalized_candidate, str):
                normalized_github_handle = normalized_candidate
                break

    if normalized_github_handle is not None:
        normalized_github_handle = normalized_github_handle.strip()

    # v3.0.0: pulse:githubOrganizationHandle is the canonical GitHub
    # organization URL. The internal `_normalize_github_org_handle`
    # strips to the bare handle (used as a reconciliation key); the
    # persisted property gets the URL form via `github_org_iri`.
    from git_metadata_extractor.canonicalization.github import github_org_iri

    normalized_github_url = github_org_iri(normalized_github_handle)

    uuid_value = _normalize_uuid_v4(normalized_identifiers.get("uuid"))
    if uuid_value is None:
        uuid_value = str(uuid4())

    normalized_identifiers["pulse:ror"] = normalized_ror
    normalized_identifiers["pulse:infoscienceOrganizationIdentifier"] = normalized_infoscience_id
    normalized_identifiers["pulse:githubOrganizationHandle"] = normalized_github_url
    normalized_identifiers["uuid"] = uuid_value
    organization["identifiers"] = normalized_identifiers
    organization["pulse:infoscienceOrganizationIdentifier"] = normalized_infoscience_id
    organization["pulse:githubOrganizationHandle"] = normalized_github_url
    if normalized_ror is not None:
        organization["schema:identifier"] = normalized_ror


def _normalize_lookup_token(token: str) -> str:
    return token.strip().lower()


def _lookup_token_variants(token: str) -> list[str]:
    candidate = token.strip()
    if not candidate:
        return []

    variants: list[str] = []
    seen: set[str] = set()

    def _add(value: str) -> None:
        normalized_value = value.strip()
        if not normalized_value:
            return
        if normalized_value in seen:
            return
        seen.add(normalized_value)
        variants.append(normalized_value)

    def _add_normalized_forms(value: str) -> None:
        lowered = _normalize_lookup_token(value)
        _add(lowered)
        accent_folded = strip_accents(lowered).strip()
        _add(accent_folded)
        collapsed = normalize_string(value)
        _add(collapsed)
        _add(collapsed.replace(" ", ""))

    raw_candidates: list[str] = []
    raw_seen: set[str] = set()

    def _add_raw(value: str | None) -> None:
        if not isinstance(value, str):
            return
        normalized_value = value.strip()
        if not normalized_value or normalized_value in raw_seen:
            return
        raw_seen.add(normalized_value)
        raw_candidates.append(normalized_value)

    _add_raw(candidate)
    if candidate.startswith("@"):
        _add_raw(candidate[1:])

    for raw_value in list(raw_candidates):
        _add_raw(PARENTHETICAL_PATTERN.sub("", raw_value))

    for raw_value in list(raw_candidates):
        for segment in LOOKUP_SPLIT_PATTERN.split(raw_value):
            segment = segment.strip()
            if len(segment) >= 3:
                _add_raw(segment)

    for raw_value in raw_candidates:
        _add_normalized_forms(raw_value)

    return variants


def _register_lookup_token(lookup: dict[str, str], token: Any, canonical_id: str) -> None:
    if not isinstance(token, str):
        return
    for normalized in _lookup_token_variants(token):
        lookup[normalized] = canonical_id


def _resolve_lookup_token(lookup: dict[str, str], token: Any) -> str | None:
    if not isinstance(token, str):
        return None
    for normalized in _lookup_token_variants(token):
        resolved = lookup.get(normalized)
        if isinstance(resolved, str):
            return resolved
    return None


def _register_person_lookup_tokens(lookup: dict[str, str], person: dict[str, Any]) -> None:
    canonical_id = person["id"]
    _register_lookup_token(lookup, canonical_id, canonical_id)
    _register_lookup_token(lookup, person.get("pulse:githubUsername"), canonical_id)
    _register_lookup_token(lookup, person.get("pulse:orcidIdentifier"), canonical_id)
    _register_lookup_token(lookup, person.get("pulse:infosciencePersonIdentifier"), canonical_id)
    _register_lookup_token(lookup, person.get("schema:name"), canonical_id)

    # v3.0.0: ORCID + GitHub fields are now URL form, but cross-entity
    # references can arrive bare (e.g., `article.schema:author =
    # ["0000-0002-..."]` from a CITATION.cff, or a contribution composite
    # built from `<bare_login>/<repo>` strings). Register the BARE shape
    # too so those references resolve to the canonical URL person id.
    from git_metadata_extractor.canonicalization.github import parse_github_user_iri
    from git_metadata_extractor.canonicalization.orcid import parse_orcid

    def _register_with_bare_alias(value: Any, parse_fn) -> None:
        _register_lookup_token(lookup, value, canonical_id)
        if isinstance(value, str):
            bare = parse_fn(value)
            if bare:
                _register_lookup_token(lookup, bare, canonical_id)

    orcid_top = person.get("pulse:orcidIdentifier")
    if isinstance(orcid_top, str):
        bare = parse_orcid(orcid_top)
        if bare:
            _register_lookup_token(lookup, bare, canonical_id)

    # Re-register GitHub username with its bare-handle alias.
    _register_with_bare_alias(person.get("pulse:githubUsername"), parse_github_user_iri)

    identifiers = person.get("identifiers")
    if isinstance(identifiers, dict):
        _register_lookup_token(lookup, identifiers.get("pulse:orcid"), canonical_id)
        nested_orcid = identifiers.get("pulse:orcid")
        if isinstance(nested_orcid, str):
            bare_nested = parse_orcid(nested_orcid)
            if bare_nested:
                _register_lookup_token(lookup, bare_nested, canonical_id)
        _register_lookup_token(
            lookup,
            identifiers.get("pulse:infosciencePersonIdentifier"),
            canonical_id,
        )
        _register_with_bare_alias(
            identifiers.get("pulse:githubUsername"),
            parse_github_user_iri,
        )
        _register_lookup_token(lookup, identifiers.get("uuid"), canonical_id)


def _organization_github_handle(organization: dict[str, Any]) -> str | None:
    """Return the BARE GitHub org handle (e.g. ``sdsc-ordes``) regardless
    of whether the persisted property carries the URL form or the legacy
    bare-handle shape. This bare-handle form is what's used as a
    reconciliation lookup key, so consumers must NOT receive the URL."""
    from git_metadata_extractor.canonicalization.github import parse_github_org_iri

    def _to_bare(value: Any) -> str | None:
        if not isinstance(value, str) or not value:
            return None
        if value.startswith(("http://", "https://")):
            return parse_github_org_iri(value)
        return value

    handle = _to_bare(organization.get("pulse:githubOrganizationHandle"))
    if handle:
        return handle
    identifiers = organization.get("identifiers")
    if isinstance(identifiers, dict):
        identifier_handle = _to_bare(identifiers.get("pulse:githubOrganizationHandle"))
        if identifier_handle:
            return identifier_handle
    return None


def _organization_source_priority(organization: dict[str, Any]) -> int:
    id_source = organization.get("idSource")
    if isinstance(id_source, str):
        return ORG_ID_SOURCE_PRIORITY.get(id_source, 0)
    if isinstance(_organization_normalized_ror(organization), str):
        return ORG_ID_SOURCE_PRIORITY["pulse:ror"]
    if isinstance(_organization_infoscience_uuid(organization), str):
        return ORG_ID_SOURCE_PRIORITY["pulse:infoscienceOrganizationIdentifier"]
    if isinstance(_organization_github_handle_key(organization), str):
        return ORG_ID_SOURCE_PRIORITY["pulse:githubOrganizationHandle"]
    return ORG_ID_SOURCE_PRIORITY["uuid"]


def _organization_identifier_count(organization: dict[str, Any]) -> int:
    identifiers = organization.get("identifiers")
    if not isinstance(identifiers, dict):
        return 0
    return sum(
        1
        for key in (
            "pulse:ror",
            "pulse:infoscienceOrganizationIdentifier",
            "pulse:githubOrganizationHandle",
            "uuid",
        )
        if isinstance(identifiers.get(key), str) and identifiers.get(key)
    )


def _organization_metadata_score(organization: dict[str, Any]) -> int:
    score = 0
    for field in (
        "schema:name",
        "schema:identifier",
        "pulse:OrganizationType",
        "pulse:githubOrganizationHandle",
        "pulse:infoscienceOrganizationIdentifier",
    ):
        value = organization.get(field)
        if isinstance(value, str) and value:
            score += 1
    followers = organization.get("pulse:githubOrgFollowers")
    if isinstance(followers, int):
        score += 1
    for field in ("aliases", "acronyms", "labels", "org:hasUnit", "org:unitOf", "pulse:owns"):
        value = organization.get(field)
        if isinstance(value, list) and value:
            score += 1
    return score


def _organization_preference_tuple(organization: dict[str, Any]) -> tuple[int, int, int]:
    return (
        _organization_source_priority(organization),
        _organization_identifier_count(organization),
        _organization_metadata_score(organization),
    )


def _normalize_ror_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate:
        return None
    if candidate.lower().startswith("https://ror.org/"):
        candidate = candidate.rsplit("/", maxsplit=1)[-1]
    candidate = candidate.lower()
    if not re.fullmatch(r"[0-9a-z]{9}", candidate):
        return None
    return f"https://ror.org/{candidate}"


def _organization_normalized_ror(organization: dict[str, Any]) -> str | None:
    identifiers = organization.get("identifiers")
    if isinstance(identifiers, dict):
        normalized = _normalize_ror_url(identifiers.get("pulse:ror"))
        if normalized is not None:
            return normalized
    for candidate in (
        organization.get("schema:identifier"),
    ):
        normalized = _normalize_ror_url(candidate)
        if normalized is not None:
            return normalized
    return None


def _organization_infoscience_uuid(organization: dict[str, Any]) -> str | None:
    identifiers = organization.get("identifiers")
    if isinstance(identifiers, dict):
        normalized = _normalize_infoscience_uuid(
            identifiers.get("pulse:infoscienceOrganizationIdentifier"),
        )
        if normalized is not None:
            return normalized
    return _normalize_infoscience_uuid(organization.get("pulse:infoscienceOrganizationIdentifier"))


def _organization_github_handle_key(organization: dict[str, Any]) -> str | None:
    handle = _organization_github_handle(organization)
    if isinstance(handle, str) and handle:
        return handle.casefold()
    return None


def _organization_name_key(organization: dict[str, Any]) -> str | None:
    name = organization.get("schema:name")
    if isinstance(name, str) and name:
        normalized = _normalize_organization_name_for_equivalence(name)
        return normalized or None
    return None


def _normalize_organization_name_for_equivalence(value: str) -> str:
    normalized = normalize_string(value)
    if not normalized:
        return ""
    normalized_tokens = [
        ORGANIZATION_NAME_EQUIVALENCE_TOKENS.get(token, token)
        for token in normalized.split()
    ]
    return " ".join(normalized_tokens)


def _dedupe_any_list(values: list[Any]) -> list[Any]:
    deduplicated: list[Any] = []
    seen: set[str] = set()
    for value in values:
        marker = repr(value)
        if isinstance(value, dict):
            marker = f"dict:{repr(sorted(value.items()))}"
        if marker in seen:
            continue
        deduplicated.append(value)
        seen.add(marker)
    return deduplicated


def _merge_organization_payload(
    canonical: dict[str, Any],
    candidate: dict[str, Any],
) -> None:
    canonical_identifiers = (
        deepcopy(canonical.get("identifiers"))
        if isinstance(canonical.get("identifiers"), dict)
        else {}
    )
    candidate_identifiers = (
        deepcopy(candidate.get("identifiers"))
        if isinstance(candidate.get("identifiers"), dict)
        else {}
    )
    for key in (
        "pulse:ror",
        "pulse:infoscienceOrganizationIdentifier",
        "pulse:githubOrganizationHandle",
        "uuid",
    ):
        if isinstance(canonical_identifiers.get(key), str) and canonical_identifiers.get(key):
            continue
        fallback_value = candidate_identifiers.get(key) or candidate.get(key)
        if isinstance(fallback_value, str) and fallback_value:
            canonical_identifiers[key] = fallback_value
    canonical["identifiers"] = canonical_identifiers

    for key in ("pulse:infoscienceOrganizationIdentifier", "pulse:githubOrganizationHandle"):
        value = canonical_identifiers.get(key)
        if isinstance(value, str) and value:
            canonical[key] = value
        elif key not in canonical:
            canonical[key] = None

    canonical_ror = _organization_normalized_ror(canonical)
    if canonical_ror is not None:
        canonical["schema:identifier"] = canonical_ror
    elif canonical.get("schema:identifier") is None and isinstance(
        candidate.get("schema:identifier"),
        str,
    ):
        canonical["schema:identifier"] = candidate["schema:identifier"]

    for field in ("schema:name", "pulse:OrganizationType"):
        if isinstance(canonical.get(field), str) and canonical.get(field):
            continue
        candidate_value = candidate.get(field)
        if isinstance(candidate_value, str) and candidate_value:
            canonical[field] = candidate_value

    if not isinstance(canonical.get("pulse:githubOrgFollowers"), int) and isinstance(
        candidate.get("pulse:githubOrgFollowers"),
        int,
    ):
        canonical["pulse:githubOrgFollowers"] = candidate["pulse:githubOrgFollowers"]

    for field in (
        "aliases",
        "acronyms",
        "labels",
        "org:hasUnit",
        "org:unitOf",
        "pulse:owns",
    ):
        merged_values: list[Any] = []
        existing_values = canonical.get(field)
        if isinstance(existing_values, list):
            merged_values.extend(existing_values)
        candidate_values = candidate.get(field)
        if isinstance(candidate_values, list):
            merged_values.extend(candidate_values)
        canonical[field] = _dedupe_any_list(merged_values)

    if not isinstance(canonical.get("type"), str) or not canonical.get("type"):
        canonical["type"] = "org:Organization"
    if not isinstance(canonical.get("shacl"), str) or not canonical.get("shacl"):
        canonical["shacl"] = "pulse:OrganizationShape"


def _organization_equivalence_groups(
    organizations: list[dict[str, Any]],
) -> list[list[int]]:
    count = len(organizations)
    if count <= 1:
        return []

    parent = list(range(count))

    def _find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def _union(left: int, right: int) -> None:
        left_root = _find(left)
        right_root = _find(right)
        # Shared handles/names cannot bridge conflicting authoritative IDs.
        if left_root == right_root or _conflicting_identifiers(
            [organizations[index] for index in range(count) if _find(index) in {left_root, right_root}],
            ("pulse:ror", "pulse:infoscienceOrganizationIdentifier"),
        ):
            return
        if left_root < right_root:
            parent[right_root] = left_root
        else:
            parent[left_root] = right_root

    by_ror: dict[str, list[int]] = defaultdict(list)
    by_infoscience: dict[str, list[int]] = defaultdict(list)
    by_handle: dict[str, list[int]] = defaultdict(list)
    for index, organization in enumerate(organizations):
        ror = _organization_normalized_ror(organization)
        if isinstance(ror, str):
            by_ror[ror].append(index)
        infoscience_id = _organization_infoscience_uuid(organization)
        if isinstance(infoscience_id, str):
            by_infoscience[infoscience_id].append(index)
        github_handle = _organization_github_handle_key(organization)
        if isinstance(github_handle, str):
            by_handle[github_handle].append(index)

    for indexed_groups in (by_ror, by_infoscience, by_handle):
        for indices in indexed_groups.values():
            if len(indices) <= 1:
                continue
            head = indices[0]
            for member in indices[1:]:
                _union(head, member)

    for left in range(count):
        left_org = organizations[left]
        left_ror = _organization_normalized_ror(left_org)
        left_infoscience = _organization_infoscience_uuid(left_org)
        left_name = _organization_name_key(left_org)
        left_handle = _organization_github_handle_key(left_org)
        for right in range(left + 1, count):
            right_org = organizations[right]
            right_ror = _organization_normalized_ror(right_org)
            right_infoscience = _organization_infoscience_uuid(right_org)
            has_cross_source_pair = (
                (isinstance(left_ror, str) and isinstance(right_infoscience, str))
                or (isinstance(right_ror, str) and isinstance(left_infoscience, str))
            )
            if not has_cross_source_pair:
                continue
            right_name = _organization_name_key(right_org)
            names_match = (
                isinstance(left_name, str)
                and isinstance(right_name, str)
                and left_name == right_name
            )
            right_handle = _organization_github_handle_key(right_org)
            handles_match = (
                isinstance(left_handle, str)
                and isinstance(right_handle, str)
                and left_handle == right_handle
            )
            if names_match or handles_match:
                _union(left, right)

    grouped: dict[int, list[int]] = defaultdict(list)
    for index in range(count):
        grouped[_find(index)].append(index)

    merged_groups = [indices for indices in grouped.values() if len(indices) > 1]
    merged_groups.sort(key=lambda indices: min(indices))
    return merged_groups


def _merge_equivalent_organizations(
    organizations: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, str], int, int]:
    groups = _organization_equivalence_groups(organizations)
    if not groups:
        return organizations, {}, 0, 0

    group_by_index: dict[int, list[int]] = {}
    for group in groups:
        for index in group:
            group_by_index[index] = group

    merged_organizations: list[dict[str, Any]] = []
    consumed_indices: set[int] = set()
    id_remap: dict[str, str] = {}
    merged_group_count = 0
    merged_entity_count = 0

    for index, organization in enumerate(organizations):
        if index in consumed_indices:
            continue

        group = group_by_index.get(index)
        if not isinstance(group, list):
            merged_organizations.append(organization)
            continue

        merged_group_count += 1
        winner_index = max(
            group,
            key=lambda candidate_index: (
                *_organization_preference_tuple(organizations[candidate_index]),
                -candidate_index,
            ),
        )
        merged = deepcopy(organizations[winner_index])
        winner_id = merged.get("id")

        for member_index in group:
            consumed_indices.add(member_index)
            member = organizations[member_index]
            member_id = member.get("id")
            if (
                member_index != winner_index
                and isinstance(member_id, str)
                and member_id
                and isinstance(winner_id, str)
                and winner_id
                and member_id != winner_id
            ):
                id_remap[member_id] = winner_id
                merged_entity_count += 1
            if member_index == winner_index:
                continue
            _merge_organization_payload(merged, member)

        merged_organizations.append(merged)

    return merged_organizations, id_remap, merged_group_count, merged_entity_count


def _apply_organization_id_remap(
    candidate: Any,
    org_id_remap: dict[str, str],
) -> str | Any:
    if isinstance(candidate, str):
        return org_id_remap.get(candidate, candidate)
    return candidate


def _apply_org_remap_to_entities(
    *,
    organizations: list[dict[str, Any]],
    repositories: list[dict[str, Any]],
    articles: list[dict[str, Any]],
    persons: list[dict[str, Any]],
    memberships: list[dict[str, Any]],
    org_id_remap: dict[str, str],
) -> None:
    if not org_id_remap:
        return

    for repository in repositories:
        owner = repository.get("pulse:ownedBy")
        if isinstance(owner, str):
            repository["pulse:ownedBy"] = _apply_organization_id_remap(owner, org_id_remap)

    for article in articles:
        source_org = article.get("schema:sourceOrganization")
        if isinstance(source_org, str):
            article["schema:sourceOrganization"] = _apply_organization_id_remap(
                source_org,
                org_id_remap,
            )

    for person in persons:
        affiliations = person.get("affiliations")
        if not isinstance(affiliations, list):
            continue
        remapped_affiliations: list[Any] = []
        for affiliation in affiliations:
            if isinstance(affiliation, str):
                remapped_affiliations.append(
                    _apply_organization_id_remap(affiliation, org_id_remap),
                )
                continue
            if isinstance(affiliation, dict):
                remapped_affiliation = deepcopy(affiliation)
                organization_id = remapped_affiliation.get("organizationId")
                if isinstance(organization_id, str):
                    remapped_affiliation["organizationId"] = _apply_organization_id_remap(
                        organization_id,
                        org_id_remap,
                    )
                remapped_affiliations.append(remapped_affiliation)
                continue
            remapped_affiliations.append(affiliation)
        person["affiliations"] = remapped_affiliations

    for membership in memberships:
        organization_id = membership.get("org:organization")
        if isinstance(organization_id, str):
            membership["org:organization"] = _apply_organization_id_remap(
                organization_id,
                org_id_remap,
            )

    for organization in organizations:
        has_units = organization.get("org:hasUnit")
        if isinstance(has_units, list):
            organization["org:hasUnit"] = _dedupe_preserve_order(
                [
                    _apply_organization_id_remap(has_unit, org_id_remap)
                    for has_unit in has_units
                    if isinstance(has_unit, str) and has_unit
                ],
            )
        unit_of = organization.get("org:unitOf")
        if isinstance(unit_of, str):
            unit_of = [unit_of]
        if isinstance(unit_of, list):
            organization["org:unitOf"] = _dedupe_preserve_order(
                [
                    _apply_organization_id_remap(parent_id, org_id_remap)
                    for parent_id in unit_of
                    if isinstance(parent_id, str) and parent_id
                ],
            )


def _organization_lookup_tokens(organization: dict[str, Any]) -> list[str]:
    tokens: list[str] = []
    for value in (
        organization.get("id"),
        organization.get("schema:name"),
        organization.get("schema:identifier"),
    ):
        if not isinstance(value, str):
            continue
        tokens.extend(_lookup_token_variants(value))

    handle = _organization_github_handle(organization)
    if isinstance(handle, str) and handle:
        tokens.extend(_lookup_token_variants(handle))
        tokens.extend(_lookup_token_variants(f"@{handle}"))

    for key in ("aliases", "acronyms"):
        values = organization.get(key)
        if not isinstance(values, list):
            continue
        for value in values:
            if isinstance(value, str):
                tokens.extend(_lookup_token_variants(value))

    labels = organization.get("labels")
    if isinstance(labels, list):
        for label_payload in labels:
            label = label_payload
            if isinstance(label_payload, dict):
                label = label_payload.get("label")
            if isinstance(label, str):
                tokens.extend(_lookup_token_variants(label))

    identifiers = organization.get("identifiers")
    if isinstance(identifiers, dict):
        for value in (
            identifiers.get("pulse:ror"),
            identifiers.get("pulse:infoscienceOrganizationIdentifier"),
            identifiers.get("pulse:githubOrganizationHandle"),
            identifiers.get("uuid"),
        ):
            if isinstance(value, str):
                tokens.extend(_lookup_token_variants(value))

    return _dedupe_preserve_order(tokens)


def _preferred_organization_id(
    *,
    existing_id: str,
    candidate_id: str,
    organizations_by_id: dict[str, dict[str, Any]],
) -> str:
    existing_org = organizations_by_id.get(existing_id)
    candidate_org = organizations_by_id.get(candidate_id)
    if not isinstance(existing_org, dict):
        return candidate_id
    if not isinstance(candidate_org, dict):
        return existing_id

    existing_rank = _organization_preference_tuple(existing_org)
    candidate_rank = _organization_preference_tuple(candidate_org)
    if candidate_rank > existing_rank:
        return candidate_id
    return existing_id


def _github_org_account_id(handle: str) -> str:
    return github_account_iri(handle) or f"{GITHUB_ORG_BASE_URI}{handle.lower()}"


def _prefer_github_unit_for_handle_token(
    *,
    token: str,
    existing_id: str,
    candidate_id: str,
    organizations_by_id: dict[str, dict[str, Any]],
) -> str | None:
    existing_org = organizations_by_id.get(existing_id)
    candidate_org = organizations_by_id.get(candidate_id)
    if not isinstance(existing_org, dict) or not isinstance(candidate_org, dict):
        return None

    existing_handle = _organization_github_handle_key(existing_org)
    candidate_handle = _organization_github_handle_key(candidate_org)
    if (
        not isinstance(existing_handle, str)
        or not isinstance(candidate_handle, str)
        or existing_handle != candidate_handle
    ):
        return None

    if token not in _lookup_token_variants(existing_handle):
        return None

    existing_is_github_unit = existing_org.get("idSource") == "pulse:githubOrganizationHandle"
    candidate_is_github_unit = candidate_org.get("idSource") == "pulse:githubOrganizationHandle"
    if existing_is_github_unit == candidate_is_github_unit:
        return None

    return existing_id if existing_is_github_unit else candidate_id


def _strip_organization_lookup_fields(organizations: list[dict[str, Any]]) -> None:
    """Drop reconciliation-only lookup fields not allowed by strict schema."""
    for organization in organizations:
        for field in ("aliases", "acronyms", "labels"):
            organization.pop(field, None)


def _build_organization_lookup_with_collisions(
    organizations: list[dict[str, Any]],
) -> tuple[dict[str, str], list[dict[str, str]]]:
    lookup: dict[str, str] = {}
    collision_records: list[dict[str, str]] = []
    seen_collision_markers: set[tuple[str, str, str]] = set()

    organizations_by_id = {
        organization["id"]: organization
        for organization in organizations
        if isinstance(organization.get("id"), str) and organization.get("id")
    }

    for organization in organizations:
        canonical_id = organization.get("id")
        if not isinstance(canonical_id, str) or not canonical_id:
            continue
        for token in _organization_lookup_tokens(organization):
            existing_id = lookup.get(token)
            if existing_id is None:
                lookup[token] = canonical_id
                continue
            if existing_id == canonical_id:
                continue
            if token == existing_id:
                continue
            if token == canonical_id:
                lookup[token] = canonical_id
                marker = (token, canonical_id, existing_id)
                if marker not in seen_collision_markers:
                    seen_collision_markers.add(marker)
                    collision_records.append(
                        {
                            "token": token,
                            "preferred_id": canonical_id,
                            "alternate_id": existing_id,
                        },
                    )
                continue
            github_unit_preferred_id = _prefer_github_unit_for_handle_token(
                token=token,
                existing_id=existing_id,
                candidate_id=canonical_id,
                organizations_by_id=organizations_by_id,
            )
            if isinstance(github_unit_preferred_id, str):
                lookup[token] = github_unit_preferred_id
                alternate_id = canonical_id if github_unit_preferred_id == existing_id else existing_id
                marker = (token, github_unit_preferred_id, alternate_id)
                if marker not in seen_collision_markers:
                    seen_collision_markers.add(marker)
                    collision_records.append(
                        {
                            "token": token,
                            "preferred_id": github_unit_preferred_id,
                            "alternate_id": alternate_id,
                        },
                    )
                continue
            preferred_id = _preferred_organization_id(
                existing_id=existing_id,
                candidate_id=canonical_id,
                organizations_by_id=organizations_by_id,
            )
            lookup[token] = preferred_id
            alternate_id = canonical_id if preferred_id == existing_id else existing_id
            marker = (token, preferred_id, alternate_id)
            if marker in seen_collision_markers:
                continue
            seen_collision_markers.add(marker)
            collision_records.append(
                {
                    "token": token,
                    "preferred_id": preferred_id,
                    "alternate_id": alternate_id,
                },
            )

    return lookup, collision_records


def _build_github_org_account_unit(
    *,
    github_handle: str,
    parent_org_id: str,
) -> dict[str, Any]:
    from git_metadata_extractor.canonicalization.github import github_org_iri

    github_org_id = _github_org_account_id(github_handle)
    # v3.0.0: persisted `pulse:githubOrganizationHandle` is the URL form.
    github_url = github_org_iri(github_handle) or github_org_id
    return {
        "id": github_org_id,
        "type": "org:Organization",
        "shacl": "pulse:OrganizationShape",
        "identifiers": {
            "pulse:ror": None,
            "pulse:infoscienceOrganizationIdentifier": None,
            "pulse:githubOrganizationHandle": github_url,
            "uuid": str(uuid4()),
        },
        "idSource": "pulse:githubOrganizationHandle",
        "schema:name": github_handle,
        "schema:identifier": None,
        "pulse:githubOrganizationHandle": github_url,
        "pulse:infoscienceOrganizationIdentifier": None,
        # A GitHub account says nothing about what kind of organization
        # holds it; "Other" would claim it is none of the listed kinds.
        "pulse:OrganizationType": None,
        "pulse:githubOrgFollowers": None,
        "org:hasUnit": [],
        "org:unitOf": [parent_org_id]
        if isinstance(parent_org_id, str) and parent_org_id
        else [],
        "pulse:owns": [],
    }


def _ensure_github_org_units_for_repository_owners(
    *,
    organizations: list[dict[str, Any]],
    repositories: list[dict[str, Any]],
) -> None:
    repository_owner_handles = {
        owner
        for repository in repositories
        for owner in [repository.get("pulse:ownedBy")]
        if isinstance(owner, str) and owner
    }
    if not repository_owner_handles:
        return

    organizations_by_id: dict[str, dict[str, Any]] = {
        organization["id"]: organization
        for organization in organizations
        if isinstance(organization.get("id"), str)
    }

    for organization in list(organizations):
        canonical_org_id = organization.get("id")
        if not isinstance(canonical_org_id, str) or not canonical_org_id:
            continue

        github_handle = _organization_github_handle(organization)
        if (
            not isinstance(github_handle, str)
            or not github_handle
            or github_handle == canonical_org_id
            or github_handle not in repository_owner_handles
        ):
            continue

        github_org_id = _github_org_account_id(github_handle)
        org_units = organization.get("org:hasUnit")
        if not isinstance(org_units, list):
            org_units = []
        organization["org:hasUnit"] = _dedupe_preserve_order(
            [
                *[
                    github_org_id if value == github_handle else value
                    for value in org_units
                    if isinstance(value, str) and value
                ],
                github_org_id,
            ],
        )

        github_unit = organizations_by_id.get(github_org_id)
        legacy_github_unit = organizations_by_id.get(github_handle)
        if github_unit is None and isinstance(legacy_github_unit, dict):
            legacy_github_unit["id"] = github_org_id
            organizations_by_id.pop(github_handle, None)
            organizations_by_id[github_org_id] = legacy_github_unit
            github_unit = legacy_github_unit
        if github_unit is None:
            github_unit = _build_github_org_account_unit(
                github_handle=github_handle,
                parent_org_id=canonical_org_id,
            )
            organizations.append(github_unit)
            organizations_by_id[github_org_id] = github_unit

        # v3.0.0: persisted `pulse:githubOrganizationHandle` is the URL
        # form. `github_handle` here is the bare lookup key, so wrap it.
        from git_metadata_extractor.canonicalization.github import github_org_iri

        github_handle_url = github_org_iri(github_handle) or github_org_id

        github_unit["org:unitOf"] = [canonical_org_id]
        github_unit["type"] = "org:Organization"
        github_unit["shacl"] = "pulse:OrganizationShape"
        github_unit["pulse:githubOrganizationHandle"] = github_handle_url

        github_identifiers = github_unit.get("identifiers")
        if not isinstance(github_identifiers, dict):
            github_identifiers = {}
        github_identifiers["pulse:githubOrganizationHandle"] = github_handle_url
        if not isinstance(github_identifiers.get("uuid"), str) or not github_identifiers.get("uuid"):
            github_identifiers["uuid"] = str(uuid4())
        github_unit["identifiers"] = github_identifiers


def _prune_unresolved_organization_hierarchy_links(
    *,
    organizations: list[dict[str, Any]],
    organization_lookup: dict[str, str],
) -> list[str]:
    organization_ids = {
        organization["id"]
        for organization in organizations
        if isinstance(organization.get("id"), str)
    }

    dropped_has_unit = 0
    dropped_unit_of = 0

    for organization in organizations:
        organization_id = organization.get("id")
        if not isinstance(organization_id, str):
            continue

        has_unit_refs = organization.get("org:hasUnit")
        canonical_has_units: list[str] = []
        if isinstance(has_unit_refs, list):
            for has_unit_ref in has_unit_refs:
                if not isinstance(has_unit_ref, str) or not has_unit_ref:
                    continue
                canonical_has_unit = _resolve_lookup_token(organization_lookup, has_unit_ref)
                # A name or acronym token can resolve to the organization
                # itself; an organization is never its own unit.
                if (
                    canonical_has_unit is None
                    or canonical_has_unit not in organization_ids
                    or canonical_has_unit == organization_id
                ):
                    dropped_has_unit += 1
                    continue
                canonical_has_units.append(canonical_has_unit)
        organization["org:hasUnit"] = _dedupe_preserve_order(canonical_has_units)

        unit_of_refs = organization.get("org:unitOf")
        if isinstance(unit_of_refs, str):
            unit_of_refs = [unit_of_refs]
        if not isinstance(unit_of_refs, list) or not unit_of_refs:
            organization["org:unitOf"] = []
            continue

        canonical_unit_of: list[str] = []
        for ref in unit_of_refs:
            if not isinstance(ref, str) or not ref:
                continue
            resolved = _resolve_lookup_token(organization_lookup, ref)
            if resolved is None or resolved not in organization_ids or resolved == organization_id:
                dropped_unit_of += 1
                continue
            canonical_unit_of.append(resolved)
        organization["org:unitOf"] = _dedupe_preserve_order(canonical_unit_of)

    warnings: list[str] = []
    if dropped_has_unit > 0 or dropped_unit_of > 0:
        warnings.append(
            (
                "Dropped unresolved organization hierarchy references during reconciliation: "
                f"org:hasUnit={dropped_has_unit}, org:unitOf={dropped_unit_of}"
            ),
        )
    return warnings


def _register_repository_lookup_tokens(
    lookup: dict[str, str],
    repository: dict[str, Any],
) -> None:
    from git_metadata_extractor.canonicalization.github import parse_github_repo_iri

    canonical_id = repository["id"]

    def _register_with_bare(value: Any) -> None:
        _register_lookup_token(lookup, value, canonical_id)
        # v3.0.0: GitHub repo handles are URL form. Also register the
        # bare `<owner>/<repo>` so legacy cross-references still resolve.
        if isinstance(value, str):
            parts = parse_github_repo_iri(value)
            if parts:
                bare = f"{parts[0]}/{parts[1]}"
                _register_lookup_token(lookup, bare, canonical_id)

    _register_lookup_token(lookup, canonical_id, canonical_id)
    _register_with_bare(repository.get("pulse:githubRepositoryHandle"))
    _register_lookup_token(lookup, repository.get("schema:citation"), canonical_id)

    identifiers = repository.get("identifiers")
    if isinstance(identifiers, dict):
        _register_with_bare(identifiers.get("pulse:githubRepositoryHandle"))
        _register_lookup_token(lookup, identifiers.get("schema:citation"), canonical_id)


def _extract_affiliation_reference(affiliation: Any) -> str | None:
    if isinstance(affiliation, str):
        return affiliation
    if isinstance(affiliation, dict):
        for key in ("organizationId", "name", "schema:name"):
            value = affiliation.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def _detect_repository_fork_cycles(repositories: list[dict[str, Any]]) -> list[str]:
    repository_ids = {
        repository["id"]
        for repository in repositories
        if isinstance(repository.get("id"), str)
    }
    graph = {
        repository["id"]: repository.get("pulse:isForkOf")
        for repository in repositories
        if isinstance(repository.get("id"), str)
        and isinstance(repository.get("pulse:isForkOf"), str)
        and repository.get("pulse:isForkOf") in repository_ids
    }

    warnings: list[str] = []
    visit_state: dict[str, int] = {}
    stack: list[str] = []

    def _visit(node_id: str) -> None:
        visit_state[node_id] = 1
        stack.append(node_id)

        target = graph.get(node_id)
        if isinstance(target, str):
            target_state = visit_state.get(target, 0)
            if target_state == 0:
                _visit(target)
            elif target_state == 1:
                cycle_start_index = stack.index(target)
                cycle_path = " -> ".join([*stack[cycle_start_index:], target])
                warnings.append(f"Circular repository fork reference detected: {cycle_path}")

        stack.pop()
        visit_state[node_id] = 2

    for node in graph:
        if visit_state.get(node, 0) == 0:
            _visit(node)

    return _dedupe_preserve_order(warnings)


def _extract_composite_pair(composite_id: Any) -> tuple[str | None, str | None]:
    """Split a composite `{personId}__{otherId}` (or legacy `_`) into halves.

    The canonical separator is `__` (double underscore) so GitHub
    usernames containing `_` round-trip. We still accept a single
    `_` for backward compatibility with any persisted edges from
    before the format switch.
    """
    if not isinstance(composite_id, str):
        return None, None
    if "__" in composite_id:
        left, right = composite_id.split("__", maxsplit=1)
    elif "_" in composite_id:
        left, right = composite_id.split("_", maxsplit=1)
    else:
        return None, None
    if not left or not right:
        return None, None
    return left, right


def _normalize_role_value(role: Any) -> str:
    """Lowercase + strip dots + collapse whitespace, for role equality.

    Treats `Ph.D Student`, `PhD Student`, and `phd  student` as equivalent
    so they merge into one canonical role rather than three rows in the
    output (issue #30 / #34).
    """
    if not isinstance(role, str):
        return ""
    cleaned = role.replace(".", "").lower()
    return re.sub(r"\s+", " ", cleaned).strip()


def _pick_membership_role(roles: list[tuple[str | None, str | None, str | None]]) -> str | None:
    """Pick the canonical role from a list of `(role, hasBeginning, hasEnd)` tuples.

    Policy (rmfranken issue #34 task list):
    1. Drop null / empty roles.
    2. If all remaining roles normalize to the same value (`_normalize_role_value`),
       pick the longest (preserves richer punctuation/case — "Ph.D Student"
       beats "PhD Student" on length).
    3. Otherwise, pick the role from the entry with the most recent
       `time:hasEnd` (fallback `time:hasBeginning`). Null dates rank lowest.
    """
    valid = [(r, b, e) for (r, b, e) in roles if isinstance(r, str) and r.strip()]
    if not valid:
        return None
    if len({_normalize_role_value(r) for r, _, _ in valid}) == 1:
        return max((r for r, _, _ in valid), key=len)
    # most-recent-dated wins; sort key prefers entries with hasEnd, then hasBeginning.
    def _date_key(entry: tuple[str | None, str | None, str | None]) -> tuple[str, str]:
        _, begin, end = entry
        return (end or "", begin or "")
    valid.sort(key=_date_key, reverse=True)
    return valid[0][0]


def _merge_membership_dates(
    dates: list[tuple[str | None, str | None]],
) -> tuple[str | None, str | None]:
    """Earliest non-null hasBeginning, latest non-null hasEnd."""
    begins = sorted(b for b, _ in dates if isinstance(b, str) and b)
    ends = sorted((e for _, e in dates if isinstance(e, str) and e), reverse=True)
    return (begins[0] if begins else None, ends[0] if ends else None)


def _person_has_orcid(person: dict[str, Any]) -> bool:
    """True when the person entity carries a verifiable ORCID iD."""
    if not isinstance(person, dict):
        return False
    direct = person.get("pulse:orcidIdentifier") or person.get("pulse:orcid")
    if isinstance(direct, str) and direct.strip():
        return True
    identifiers = person.get("identifiers")
    if isinstance(identifiers, dict):
        for key in ("pulse:orcid", "pulse:orcidIdentifier"):
            value = identifiers.get(key)
            if isinstance(value, str) and value.strip():
                return True
    return False


def _org_has_ror(organization: dict[str, Any]) -> bool:
    """True when the organisation entity carries a verifiable ROR id."""
    if not isinstance(organization, dict):
        return False
    direct = organization.get("pulse:ror") or organization.get("schema:identifier")
    if isinstance(direct, str) and direct.strip().startswith("https://ror.org/"):
        return True
    if isinstance(organization.get("id"), str) and organization["id"].startswith("https://ror.org/"):
        return True
    identifiers = organization.get("identifiers")
    if isinstance(identifiers, dict):
        ror = identifiers.get("pulse:ror")
        if isinstance(ror, str) and ror.strip().startswith("https://ror.org/"):
            return True
    return False


def _org_has_authority(organization: dict[str, Any]) -> bool:
    """True when the organisation has any verifiable cross-registry id.

    Broader than `_org_has_ror`: accepts ROR, Infoscience orgunit
    records, github org URLs, and the `urn:pulse:` synthesized stubs
    that `demote_github_props_to_units` emits with a `schema:name`.
    The purpose is to distinguish "real org with a registered identifier"
    from "free-text name we can't dereference" — the former gets a pass
    in the evidence-floor when the person side is already ORCID-anchored.
    """
    if not isinstance(organization, dict):
        return False
    if _org_has_ror(organization):
        return True
    org_id = organization.get("id") or organization.get("@id")
    if isinstance(org_id, str):
        if org_id.startswith("https://github.com/"):
            return True
        if org_id.startswith("https://infoscience.epfl.ch/"):
            return True
        if org_id.startswith("urn:pulse:") and isinstance(
            organization.get("schema:name"), str,
        ):
            return bool(organization["schema:name"].strip())
    identifiers = organization.get("identifiers")
    if isinstance(identifiers, dict):
        if identifiers.get("pulse:infoscienceOrganizationIdentifier"):
            return True
        if identifiers.get("pulse:githubOrganizationHandle"):
            return True
    return False


# Where the rule-based person agent keeps the GitHub profile `company` field
# (`gme-internal:company` once projected).
PERSON_COMPANY_KEYS: tuple[str, ...] = ("_company", "gme-internal:company")
SELF_DECLARED_MEMBERSHIP_SOURCE = "github_profile_company"


def _affiliation_text_key(value: Any) -> str | None:
    """Comparison key for an affiliation string: no `@`, case or spacing."""
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", value.strip().lstrip("@").strip())
    text = text.rstrip(" ,.;:").casefold()
    return text or None


def person_company_text(person: dict[str, Any] | None) -> str | None:
    """The person's self-declared GitHub profile `company`, if any."""
    if not isinstance(person, dict):
        return None
    for key in PERSON_COMPANY_KEYS:
        value = person.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _organization_name_variants(organization: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for key in ("schema:name", "_original_name"):
        value = organization.get(key)
        if isinstance(value, str):
            names.append(value)
    for key in ("aliases", "_aliases", "labels", "_labels"):
        values = organization.get(key)
        if not isinstance(values, list):
            continue
        for value in values:
            label = value.get("label") if isinstance(value, dict) else value
            if isinstance(label, str):
                names.append(label)
    identifiers = organization.get("identifiers")
    for value in (
        organization.get("pulse:githubOrganizationHandle"),
        identifiers.get("pulse:githubOrganizationHandle") if isinstance(identifiers, dict) else None,
    ):
        handle = _normalize_github_org_handle(value, allow_plain_handle=False)
        if handle:
            names.append(handle)
    return names


def self_declared_company(
    person: dict[str, Any] | None, organization: dict[str, Any] | None,
) -> str | None:
    """The person's GitHub `company` text when it names `organization`.

    The company field is the person's own, current declaration of where they
    work. It names the organization when it equals the organization's name, a
    name it was found under, or its GitHub handle (`@sdsc-ordes`); a
    handle-list company (`@a, @b`) names each of its handles. Returns the
    company text (the evidence), or None.
    """
    from git_metadata_extractor.canonicalization.github import (  # noqa: PLC0415
        split_github_handle_list,
    )

    if not isinstance(organization, dict):
        return None
    company = person_company_text(person)
    if company is None:
        return None
    declared = {
        key: company
        for text in [company, *(split_github_handle_list(company) or [])]
        if (key := _affiliation_text_key(text))
    }
    for name in _organization_name_variants(organization):
        if _affiliation_text_key(name) in declared:
            return company
    return None


def self_declared_membership_evidence(person: dict[str, Any] | None, company: str) -> dict[str, Any]:
    """Internal evidence record for a Membership read off a GitHub profile."""
    profile = None
    if isinstance(person, dict):
        identifiers = person.get("identifiers")
        profile = person.get("pulse:githubUsername") or (
            identifiers.get("pulse:githubUsername") if isinstance(identifiers, dict) else None
        )
    return {
        "source": SELF_DECLARED_MEMBERSHIP_SOURCE,
        "retrieval": "github.get_user",
        "profile": profile if isinstance(profile, str) else None,
        "text": company,
        # The company field says where the person works now; it carries no
        # dates and no role, and none are claimed.
        "status": "current",
    }


def _membership_org_ref(membership: dict[str, Any]) -> str | None:
    target = membership.get("org:organization")
    if isinstance(target, dict):
        target = target.get("@id") or target.get("id")
    return target if isinstance(target, str) and target else None


def _membership_person_ref(membership: dict[str, Any]) -> str | None:
    person_ref = membership.get("_person_ref")
    if isinstance(person_ref, str) and person_ref:
        return person_ref
    identifiers = membership.get("identifiers")
    composite = identifiers.get("pulse:composite") if isinstance(identifiers, dict) else None
    for candidate in (composite, membership.get("id")):
        if isinstance(candidate, str) and "__" in candidate:
            left = candidate.split("__", 1)[0]
            if left:
                return left
    return None


def _membership_qualifier(membership_id: Any) -> str:
    """The ``__<qualifier>`` of a ``<person>__<org>__<qualifier>`` id, else "".

    It tells a membership from the person's others in the organization.
    """
    parts = membership_id.split("__") if isinstance(membership_id, str) else []
    return "".join(f"__{part}" for part in parts[2:])


def repoint_memberships(
    reconciled: ReconciledEntities,
    rewrites: dict[str, str],
    *,
    source: str | None = None,
) -> int:
    """Move every Membership of an organization in `rewrites` to its target.

    Late stages re-anchor or replace organizations after reconciliation
    (placeholder → ROR, `@handle` placeholder → GitHub organization, an
    unidentifiable unit → its parent). Their Memberships live in
    `reconciled.memberships` (reconciliation, rescue) and in
    `entities["memberships"]` (late producers), often the same dict in both;
    each is rewritten once: `org:organization`, the `person__org` composite id
    and the Person's `org:hasMembership` reference. A Membership whose new
    composite already exists is merged into it (role and dates fill gaps) and
    removed, so a person never holds two Memberships of one organization.
    Returns the number of Memberships moved.
    """
    rewrites = {old: new for old, new in rewrites.items() if old and new and old != new}
    if not rewrites:
        return 0
    bucket = reconciled.entities.get("memberships")
    collections = [reconciled.memberships, *([bucket] if isinstance(bucket, list) else [])]
    unique: dict[int, dict[str, Any]] = {}
    for collection in collections:
        for membership in collection:
            if isinstance(membership, dict):
                unique.setdefault(id(membership), membership)

    by_id: dict[str, dict[str, Any]] = {}
    for membership in unique.values():
        membership_id = membership.get("id")
        if isinstance(membership_id, str) and _membership_org_ref(membership) not in rewrites:
            by_id.setdefault(membership_id, membership)

    id_map: dict[str, str] = {}
    removed: set[int] = set()
    moved = 0
    for membership in unique.values():
        old_org = _membership_org_ref(membership)
        if old_org not in rewrites:
            continue
        new_org = _resolve_identity_remap(rewrites[old_org], rewrites)
        person_ref = _membership_person_ref(membership)
        old_id = membership.get("id")
        new_id = old_id
        if person_ref is not None and membership.get("idSource") != "uuid":
            new_id = f"{person_ref}__{new_org}{_membership_qualifier(old_id)}"
        existing = by_id.get(new_id) if isinstance(new_id, str) else None
        moved += 1
        if existing is not None and existing is not membership:
            for key in ("org:role", "time:hasBeginning", "time:hasEnd"):
                if not existing.get(key) and membership.get(key):
                    existing[key] = membership[key]
            evidence = [*(existing.get("_evidence") or []), *(membership.get("_evidence") or [])]
            if evidence:
                existing["_evidence"] = _dedupe_any_list(evidence)
            removed.add(id(membership))
        else:
            membership["org:organization"] = new_org
            identifiers = membership.get("identifiers")
            if person_ref is not None and isinstance(identifiers, dict):
                identifiers["pulse:composite"] = f"{person_ref}__{new_org}"
            membership["id"] = new_id
            membership.setdefault("_rerouted_from", old_org)
            if source:
                membership["_source"] = source
            if isinstance(new_id, str):
                by_id[new_id] = membership
        if isinstance(old_id, str) and isinstance(new_id, str) and old_id != new_id:
            id_map[old_id] = new_id

    if removed:
        reconciled.memberships = [m for m in reconciled.memberships if id(m) not in removed]
        if isinstance(bucket, list):
            reconciled.entities["memberships"] = [m for m in bucket if id(m) not in removed]
    if id_map:
        for person in reconciled.entities.get("persons") or []:
            refs = person.get("org:hasMembership") if isinstance(person, dict) else None
            if not isinstance(refs, list):
                continue
            rewritten: list[Any] = []
            for ref in refs:
                ref_id = ref.get("@id") if isinstance(ref, dict) else ref
                moved_to = id_map.get(ref_id) if isinstance(ref_id, str) else None
                rewritten.append(moved_to or ref)
            person["org:hasMembership"] = _dedupe_any_list(rewritten)
    return moved


def organization_is_anchored(organization: dict[str, Any]) -> bool:
    """Whether an organization carries an identifier the strict shape accepts.

    `pulse:OrganizationShape` needs `schema:identifier` (ROR),
    `pulse:githubOrganizationHandle` or `pulse:infoscienceOrganizationIdentifier`;
    one without any of them is excluded by strict validation.
    """
    if not isinstance(organization, dict):
        return False
    identifiers = organization.get("identifiers")
    identifiers = identifiers if isinstance(identifiers, dict) else {}
    for value in (
        organization.get("schema:identifier"),
        organization.get("pulse:githubOrganizationHandle"),
        organization.get("pulse:infoscienceOrganizationIdentifier"),
        identifiers.get("pulse:ror"),
        identifiers.get("pulse:githubOrganizationHandle"),
        identifiers.get("pulse:infoscienceOrganizationIdentifier"),
    ):
        if isinstance(value, str) and value.strip():
            return True
    return False


def reroute_unanchored_unit_memberships(reconciled: ReconciledEntities) -> list[str]:
    """Move Memberships of an unidentifiable unit to its identified parent.

    A lab named only in free text ("Eliceiri/LOCI lab, UW-Madison") has no
    identifier and is excluded by strict validation — and its Memberships
    with it. When a resolver placed it under exactly one identified
    organization in the graph (`org:unitOf`, e.g. the university's ROR
    record), the person is a member of that organization: the Membership
    moves there instead of disappearing. Units with several identified
    parents are left alone.
    """
    organizations = [o for o in reconciled.entities.get("organizations") or [] if isinstance(o, dict)]
    anchored = {
        o["id"]: o for o in organizations
        if isinstance(o.get("id"), str) and organization_is_anchored(o)
    }
    rewrites: dict[str, str] = {}
    names: dict[str, tuple[Any, Any]] = {}
    for organization in organizations:
        org_id = organization.get("id")
        if not isinstance(org_id, str) or org_id in anchored:
            continue
        parents = organization.get("org:unitOf")
        parents = parents if isinstance(parents, list) else [parents]
        targets = _dedupe_preserve_order([
            ref for parent in parents
            if isinstance(ref := (parent.get("@id") if isinstance(parent, dict) else parent), str)
            and ref in anchored and ref != org_id
        ])
        if len(targets) == 1:
            rewrites[org_id] = targets[0]
            names[org_id] = (organization.get("schema:name"), anchored[targets[0]].get("schema:name"))
    if not rewrites:
        return []
    memberships = {
        id(m): m
        for m in [*reconciled.memberships, *(reconciled.entities.get("memberships") or [])]
        if isinstance(m, dict)
    }
    affected = {
        org_id: sum(1 for m in memberships.values() if _membership_org_ref(m) == org_id)
        for org_id in rewrites
    }
    repoint_memberships(reconciled, rewrites, source="unit_parent_reroute")
    return [
        (
            f"Rerouted {count} Membership(s) of unidentified unit {org_id!r} "
            f"({names[org_id][0]!r}) to its parent {rewrites[org_id]!r} ({names[org_id][1]!r})."
        )
        for org_id, count in affected.items()
        if count
    ]


def _normalize_membership_entities(
    memberships: list[dict[str, Any]],
    *,
    person_lookup: dict[str, str],
    organization_lookup: dict[str, str],
    persons_by_id: dict[str, dict[str, Any]] | None = None,
    organizations_by_id: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], set[tuple[str, str]], list[str]]:
    # Buffer by canonical id so duplicates (issue #30/#34) merge their role
    # and date fields instead of one silently shadowing the other.
    buckets: dict[str, list[dict[str, Any]]] = {}
    bucket_order: list[str] = []
    covered_pairs: set[tuple[str, str]] = set()
    warnings: list[str] = []

    for membership in memberships:
        composite_id_ref: Any = membership.get("id")
        identifiers = membership.get("identifiers")
        if isinstance(identifiers, dict):
            composite_id_ref = identifiers.get("pulse:composite") or composite_id_ref

        person_ref, org_ref = _extract_composite_pair(composite_id_ref)
        organization_ref = membership.get("org:organization")
        if isinstance(organization_ref, str):
            org_ref = organization_ref

        canonical_person_id = _resolve_lookup_token(person_lookup, person_ref)
        canonical_org_id = _resolve_lookup_token(organization_lookup, org_ref)
        if canonical_person_id is None or canonical_org_id is None:
            warnings.append(
                (
                    "Unresolved class membership reference during reconciliation: "
                    f"id={membership.get('id')}, person={person_ref}, organization={org_ref}"
                ),
            )
            continue

        # `__` (double underscore) matches the agents' new composite
        # convention so the @id round-trips through `_extract_composite_pair`
        # even when personId or orgId contain `_` (GitHub usernames may).
        canonical_membership_id = f"{canonical_person_id}__{canonical_org_id}"
        covered_pairs.add((canonical_person_id, canonical_org_id))

        normalized_membership = deepcopy(membership)
        normalized_identifiers = (
            deepcopy(identifiers)
            if isinstance(identifiers, dict)
            else {}
        )
        normalized_identifiers["pulse:composite"] = canonical_membership_id
        uuid_value = normalized_identifiers.get("uuid")
        if not isinstance(uuid_value, str) or not uuid_value:
            normalized_identifiers["uuid"] = str(uuid4())

        normalized_membership["id"] = canonical_membership_id
        normalized_membership["type"] = "org:Membership"
        normalized_membership["shacl"] = "pulse:MembershipShape"
        normalized_membership["identifiers"] = normalized_identifiers
        normalized_membership["idSource"] = "pulse:composite"
        normalized_membership["org:organization"] = canonical_org_id
        # The person side rides on the internal `_person_ref` (stripped from
        # output). NOT a public `org:member`: pulse:MembershipShape is
        # `sh:closed` and the strict schema is `additionalProperties:false`,
        # neither of which allows `org:member` — stamping it got the whole
        # Membership excluded by strict validation. Nothing downstream reads it.
        normalized_membership["_person_ref"] = canonical_person_id
        if not isinstance(normalized_membership.get("org:role"), str):
            normalized_membership["org:role"] = None
        if not isinstance(normalized_membership.get("time:hasBeginning"), str):
            normalized_membership["time:hasBeginning"] = None
        if not isinstance(normalized_membership.get("time:hasEnd"), str):
            normalized_membership["time:hasEnd"] = None

        if canonical_membership_id not in buckets:
            buckets[canonical_membership_id] = []
            bucket_order.append(canonical_membership_id)
        buckets[canonical_membership_id].append(normalized_membership)

    normalized_memberships: list[dict[str, Any]] = []
    for canonical_id in bucket_order:
        group = buckets[canonical_id]
        if len(group) == 1:
            normalized_memberships.append(group[0])
            continue

        # Merge >1 duplicates per issue #30 / #34. First entry wins for
        # opaque fields (uuid, identifiers); role + dates use the
        # resolution policies above.
        base = group[0]
        roles = [
            (m.get("org:role"), m.get("time:hasBeginning"), m.get("time:hasEnd"))
            for m in group
        ]
        dates = [(m.get("time:hasBeginning"), m.get("time:hasEnd")) for m in group]
        merged_role = _pick_membership_role(roles)
        merged_begin, merged_end = _merge_membership_dates(dates)
        base["org:role"] = merged_role
        base["time:hasBeginning"] = merged_begin
        base["time:hasEnd"] = merged_end
        warnings.append(
            f"Merged {len(group)} duplicate memberships at {canonical_id} "
            f"(roles seen: {sorted({r for r, _, _ in roles if r})!r} → "
            f"{merged_role!r}).",
        )
        normalized_memberships.append(base)

    # Membership evidence floor (issue #A). Default drop: role unset AND
    # no dates AND nothing better to anchor on. The trade-off observed
    # in the deeplabcut audit (current vs develop branch, 2026-05-20):
    # the strict floor correctly removes phantom affiliations like
    # `Statistics Botswana` and `Apple` from contributors whose
    # connection to the project is unverifiable, but it also drops
    # genuine ORCID/ROR-confirmed links — e.g. Mackenzie Mathis's
    # AdaptiveMotorControlLab membership — when Infoscience/ORCID
    # surfaced the link without dates.
    #
    # Softened rule: keep the membership when it has role OR dates OR
    # both endpoints carry authoritative identifiers (Person with ORCID
    # iD AND Organisation with ROR id). The double-authority condition
    # is the bar that re-admits AdaptiveMotorControlLab-class records
    # while still rejecting the "GitHub-handle-only person → arbitrary
    # ROR org" weak chain that produced Statistics Botswana.
    #
    # A Membership the person declared themselves — their GitHub profile
    # `company` names the organization — is kept too, as a current
    # affiliation with no role and no dates (see `self_declared_company`).
    persons_by_id = persons_by_id or {}
    organizations_by_id = organizations_by_id or {}

    # Track dropped affiliation names per person so the evidence trail
    # survives even when the materialised Membership entity is filtered.
    # User instruction (2026-05-20): "mientras aparezcan en la evidencia
    # está bien" — they want to see e.g. "AdaptiveMotorControlLab" was
    # dropped for Mackenzie Mathis even if it can't enter the graph.
    dropped_affiliations_by_person: dict[str, list[dict[str, Any]]] = {}

    evidence_filtered: list[dict[str, Any]] = []
    for membership in normalized_memberships:
        role = membership.get("org:role")
        begin = membership.get("time:hasBeginning")
        end = membership.get("time:hasEnd")
        has_role = isinstance(role, str) and role.strip()
        has_dates = (isinstance(begin, str) and begin.strip()) or (
            isinstance(end, str) and end.strip()
        )

        # Authority anchor: the Person side carries a verifiable ORCID
        # iD AND the Organisation side carries some registered identifier.
        person_id = membership.get("_person_ref")
        org_id = membership.get("org:organization")
        person_entity = persons_by_id.get(person_id) if isinstance(person_id, str) else None
        org_entity = organizations_by_id.get(org_id) if isinstance(org_id, str) else None
        has_authority_anchor = _person_has_orcid(person_entity) and _org_has_authority(org_entity)
        # Self-declared: the person's own GitHub profile `company` names this
        # organization. That is evidence of a current affiliation, stated by
        # the person, even with no role, no dates and no ORCID/ROR pair; a
        # Membership a model inferred without such a statement stays subject
        # to the floor.
        company = self_declared_company(person_entity, org_entity)

        if company is not None:
            evidence = self_declared_membership_evidence(person_entity, company)
            existing_evidence = membership.get("_evidence")
            membership["_evidence"] = _dedupe_any_list(
                [*(existing_evidence if isinstance(existing_evidence, list) else []), evidence],
            )
            if not (has_role or has_dates or has_authority_anchor):
                membership.setdefault("_source", SELF_DECLARED_MEMBERSHIP_SOURCE)
                person_label = (
                    person_entity.get("schema:name") if isinstance(person_entity, dict) else None
                ) or person_id
                warnings.append(
                    "Kept self-declared Membership "
                    f"{membership.get('id')!r} (person={person_label!r}, "
                    f"GitHub profile company={company!r}; current, no role or dates claimed).",
                )
        if has_role or has_dates or has_authority_anchor or company is not None:
            evidence_filtered.append(membership)
            continue
        # Drop, but preserve the evidence — name the Person + Org in the
        # warning, and stash the affiliation snippet on the Person.
        person_name = (
            person_entity.get("schema:name") if isinstance(person_entity, dict) else None
        )
        org_name = (
            org_entity.get("schema:name") if isinstance(org_entity, dict) else None
        ) or "<unknown org>"
        warnings.append(
            "Dropped evidence-free Membership "
            f"{membership.get('id')!r} (person={person_name!r}, org={org_name!r}, "
            "no role / no dates / no ORCID+ROR anchor — no confirmable connection).",
        )
        if isinstance(person_id, str):
            # Preserve the original affiliation *text* (an unanchored-but-real
            # affiliation), not just the opaque org id. Prefer the placeholder
            # org's `_original_name`, fall back to its `schema:name`, then the
            # computed display name — so `text` survives even when `org_name`
            # would have been filtered to None.
            aff_text = None
            if isinstance(org_entity, dict):
                aff_text = org_entity.get("_original_name") or org_entity.get("schema:name")
            if not aff_text and org_name != "<unknown org>":
                aff_text = org_name
            dropped_affiliations_by_person.setdefault(person_id, []).append(
                {
                    "text": aff_text,
                    "org_id": org_id,
                    "org_name": org_name if org_name != "<unknown org>" else None,
                    "membership_id": membership.get("id"),
                    "source": "membership_evidence_floor",
                    "reason": "no role / no dates / no ORCID+ROR anchor",
                    "unresolved": True,
                },
            )

    # Stamp dropped-affiliations evidence on each affected Person. The
    # `_dropped_affiliations` field is internal (underscore prefix is
    # stripped before SHACL gate + JSON-LD output) — its purpose is
    # auditability via the raw pipeline payload, not the canonical
    # ontology output.
    for pid, dropped in dropped_affiliations_by_person.items():
        person_entity = persons_by_id.get(pid)
        if isinstance(person_entity, dict):
            existing = person_entity.get("_dropped_affiliations") or []
            if isinstance(existing, list):
                person_entity["_dropped_affiliations"] = existing + dropped

    return evidence_filtered, covered_pairs, warnings


def _normalize_contribution_entities(  # noqa: C901
    contributions: list[dict[str, Any]],
    *,
    person_lookup: dict[str, str],
    repository_lookup: dict[str, str],
) -> tuple[list[dict[str, Any]], set[tuple[str, str]], list[str]]:
    normalized_contributions: list[dict[str, Any]] = []
    covered_pairs: set[tuple[str, str]] = set()
    warnings: list[str] = []
    seen_contribution_ids: set[str] = set()

    for contribution in contributions:
        composite_id_ref: Any = contribution.get("id")
        identifiers = contribution.get("identifiers")
        if isinstance(identifiers, dict):
            composite_id_ref = identifiers.get("pulse:composite") or composite_id_ref

        person_ref, repository_ref = _extract_composite_pair(composite_id_ref)
        schema_author = contribution.get("schema:author")
        if isinstance(schema_author, str):
            person_ref = schema_author
        contribution_to = contribution.get("pulse:contributionTo")
        if isinstance(contribution_to, str):
            repository_ref = contribution_to

        canonical_person_id = _resolve_lookup_token(person_lookup, person_ref)
        canonical_repository_id = _resolve_lookup_token(repository_lookup, repository_ref)
        if canonical_person_id is None or canonical_repository_id is None:
            warnings.append(
                (
                    "Unresolved class contribution reference during reconciliation: "
                    f"id={contribution.get('id')}, person={person_ref}, "
                    f"repository={repository_ref}"
                ),
            )
            continue

        # `__` separator — same rationale as membership composites.
        canonical_contribution_id = f"{canonical_person_id}__{canonical_repository_id}"
        if canonical_contribution_id in seen_contribution_ids:
            continue
        seen_contribution_ids.add(canonical_contribution_id)
        covered_pairs.add((canonical_person_id, canonical_repository_id))

        normalized_contribution = deepcopy(contribution)
        normalized_identifiers = (
            deepcopy(identifiers)
            if isinstance(identifiers, dict)
            else {}
        )
        normalized_identifiers["pulse:composite"] = canonical_contribution_id
        uuid_value = normalized_identifiers.get("uuid")
        if not isinstance(uuid_value, str) or not uuid_value:
            normalized_identifiers["uuid"] = str(uuid4())

        contribution_count = normalized_contribution.get("pulse:contributionCount")
        if not isinstance(contribution_count, int) or contribution_count < 0:
            contribution_count = 0

        normalized_contribution["id"] = canonical_contribution_id
        normalized_contribution["type"] = "pulse:Contribution"
        normalized_contribution["shacl"] = "pulse:ContributionShape"
        normalized_contribution["identifiers"] = normalized_identifiers
        normalized_contribution["idSource"] = "pulse:composite"
        normalized_contribution["schema:author"] = canonical_person_id
        normalized_contribution["pulse:contributionTo"] = canonical_repository_id
        normalized_contribution["pulse:contributionCount"] = contribution_count
        if not isinstance(normalized_contribution.get("pulse:firstContributionDate"), str):
            normalized_contribution["pulse:firstContributionDate"] = None
        if not isinstance(normalized_contribution.get("pulse:lastContributionDate"), str):
            normalized_contribution["pulse:lastContributionDate"] = None

        normalized_contributions.append(normalized_contribution)

    return normalized_contributions, covered_pairs, warnings


def _merge_identity_payload(target: dict[str, Any], incoming: dict[str, Any]) -> None:
    """Keep established scalar facts/UUIDs; retain complementary source facts."""
    for key, value in incoming.items():
        existing = target.get(key)
        if existing is None or existing == "":
            target[key] = deepcopy(value)
        elif isinstance(existing, dict) and isinstance(value, dict):
            _merge_identity_payload(existing, value)
        elif isinstance(existing, list) and isinstance(value, list):
            target[key] = _dedupe_any_list(existing + value)


def _conflicting_identifiers(entities: list[dict[str, Any]], keys: tuple[str, ...]) -> bool:
    return any(
        len({value.casefold() for entity in entities if (value := entity["identifiers"].get(key))}) > 1
        for key in keys
    )


def _normalize_identity(entity, normalizer, resolver, keys, remap) -> None:
    previous_id = entity.get("id")
    identifiers = entity.setdefault("identifiers", {})
    source = entity.get("idSource")
    if isinstance(identifiers, dict) and source in keys and not identifiers.get(source):
        identifiers[source] = previous_id
    normalizer(entity)
    identifiers = entity["identifiers"]
    # Accepted facts take precedence over a stale pre-enrichment ID.
    if any(identifiers.get(key) for key in keys):
        candidate = {key: value for key, value in entity.items() if key not in {"id", "idSource"}}
        entity["id"], entity["idSource"] = resolver(candidate)
    elif not previous_id:
        entity["id"], entity["idSource"] = identifiers["uuid"], "uuid"
    if isinstance(previous_id, str) and previous_id != entity["id"]:
        remap[previous_id] = entity["id"]


def _compatible_identity_matches(entity, retained, keys) -> list[dict[str, Any]]:
    matches = []
    for other in retained:
        if _conflicting_identifiers([entity, other], keys):
            continue
        shared = any(entity["identifiers"].get(key) and other["identifiers"].get(key) for key in keys)
        if not shared and entity["id"] != other["id"]:
            continue
        # Institution and explicitly linked GitHub account unit stay separate.
        if entity["id"] in (other.get("org:unitOf") or []) or other["id"] in (entity.get("org:unitOf") or []):
            continue
        matches.append(other)
    return [] if _conflicting_identifiers(matches, keys) else matches


def _merge_identity_bucket(entities, normalizer, resolver, keys, remap) -> list[dict[str, Any]]:
    retained: list[dict[str, Any]] = []
    for entity in entities:
        _normalize_identity(entity, normalizer, resolver, keys, remap)
        matches = _compatible_identity_matches(entity, retained, keys)
        if not matches:
            retained.append(entity)
            continue
        target = matches[0]
        previous_ids = [other["id"] for other in matches] + [entity["id"]]
        for other in matches[1:]:
            _merge_identity_payload(target, other)
            retained.remove(other)
        _merge_identity_payload(target, entity)
        _normalize_identity(target, normalizer, resolver, keys, remap)
        remap.update({old_id: target["id"] for old_id in previous_ids if old_id != target["id"]})
    return retained


def _resolve_identity_remap(value: str, remap: dict[str, str]) -> str:
    seen: set[str] = set()
    while value in remap and value not in seen:
        seen.add(value)
        value = remap[value]
    return value


def _rewrite_composite_identities(entities: list[dict[str, Any]], remap: dict[str, str]) -> None:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for entity in entities:
        old_id = entity.get("id")
        if isinstance(old_id, str) and "__" in old_id:
            left, right = old_id.split("__", 1)
            composite = f"{_resolve_identity_remap(left, remap)}__{_resolve_identity_remap(right, remap)}"
            groups[composite].append(entity)
    for composite, members in groups.items():
        for entity in members:
            old_id = entity["id"]
            identifiers = entity.setdefault("identifiers", {})
            identifiers["pulse:composite"] = composite
            new_id = composite
            if len(members) > 1:
                # Equal endpoints need not mean equal roles/dates/counts.
                # Keep each record using the existing UUID fallback contract.
                identifiers.setdefault("uuid", str(uuid4()))
                new_id = identifiers["uuid"]
                entity["idSource"] = "uuid"
            if old_id != new_id:
                remap[old_id] = new_id
            entity["id"] = new_id


_MEMBERSHIP_SLUG_RE = re.compile(r"[^0-9a-z]+")


def _membership_slug(value: str) -> str:
    return _MEMBERSHIP_SLUG_RE.sub("-", strip_accents(value).casefold()).strip("-")


def _membership_endpoints(
    membership: dict[str, Any], remap: dict[str, str],
) -> tuple[str, str] | None:
    """``(person, organization)`` of a membership, after the identity remap."""
    person = _membership_person_ref(membership)
    org = _membership_org_ref(membership)
    if org is None:
        identifiers = membership.get("identifiers")
        composite = identifiers.get("pulse:composite") if isinstance(identifiers, dict) else None
        for candidate in (membership.get("id"), composite):
            parts = candidate.split("__") if isinstance(candidate, str) else []
            if len(parts) > 1 and parts[1]:
                org = parts[1]
                break
    if not person or not org:
        return None
    return _resolve_identity_remap(person, remap), _resolve_identity_remap(org, remap)


def _membership_content(membership: dict[str, Any]) -> tuple[str, str, str]:
    """``(role, start, end)`` as they decide whether two memberships are one."""

    def _date(value: Any) -> str:
        return value.strip() if isinstance(value, str) else ""

    return (
        _normalize_role_value(membership.get("org:role")),
        _date(membership.get("time:hasBeginning")),
        _date(membership.get("time:hasEnd")),
    )


def _merge_membership_records(target: dict[str, Any], incoming: dict[str, Any]) -> None:
    """Fold an identical membership into ``target``; the longer spelling of
    an equal role wins, as in `_pick_membership_role`."""
    roles = [m.get("org:role") for m in (target, incoming)]
    _merge_identity_payload(target, incoming)
    if all(isinstance(role, str) for role in roles) and len(roles[1].strip()) > len(roles[0].strip()):
        target["org:role"] = roles[1]


def _membership_ids(plain: str, contents: list[tuple[str, str, str]]) -> list[str]:
    """Stable ids for the distinct memberships of one person in one organization.

    ``contents`` is sorted with the undated record first. That one (else the
    earliest) keeps ``<person>__<org>``; each other is qualified by its start
    date, else its end date, else its role, and by more of them (then a hash)
    only when that is taken.
    """
    ids = [plain]
    for content in contents[1:]:
        role, start, end = content
        slugs = [slug for slug in map(_membership_slug, (start, end, role)) if slug]
        candidates = [f"{plain}__{slugs[0]}"] if slugs else []
        if len(slugs) > 1:
            candidates.append(f"{plain}__{'__'.join(slugs)}")
        digest = hashlib.sha256(repr(content).encode()).hexdigest()[:8]
        candidates.append(f"{plain}__{'__'.join([*slugs, digest])}")
        ids.append(next(candidate for candidate in candidates if candidate not in ids))
    return ids


def _settle_membership_group(plain: str, members: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One person's memberships in one organization: identical ones merged,
    each distinct one given its id (in place)."""
    distinct: dict[tuple[str, str, str], dict[str, Any]] = {}
    for membership in members:
        content = _membership_content(membership)
        if content in distinct:
            _merge_membership_records(distinct[content], membership)
        else:
            distinct[content] = membership
    contents = sorted(distinct, key=lambda c: (bool(c[1] or c[2]), c[1], c[2], c[0]))
    settled = [distinct[content] for content in contents]
    for membership, new_id in zip(settled, _membership_ids(plain, contents), strict=True):
        identifiers = membership.setdefault("identifiers", {})
        if isinstance(identifiers, dict):
            identifiers["pulse:composite"] = plain
        membership["id"] = new_id
        membership["idSource"] = "pulse:composite"
    return settled


def _rewrite_membership_identities(
    memberships: list[dict[str, Any]], remap: dict[str, str],
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Give each membership a stable id; merge the ones that say the same.

    A person's memberships in one organization with the same role and dates
    (none included) are one membership. Distinct ones keep distinct, stable
    ids (see `_membership_ids`) instead of random UUIDs, so the same
    membership has the same IRI in every run. Returns the memberships and,
    for every old or new id of a person-organization pair, all its final ids,
    so a person's ``org:hasMembership`` can point at each of them.
    """
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    result: list[dict[str, Any]] = []
    for membership in memberships:
        endpoints = _membership_endpoints(membership, remap)
        if endpoints is None or not groups[endpoints]:
            result.append(membership)  # a group's first holds its place
        if endpoints is not None:
            groups[endpoints].append(membership)

    references: dict[str, list[str]] = {}
    placed: dict[int, list[dict[str, Any]]] = {}
    for (person, org), members in groups.items():
        old_ids = [m["id"] for m in members if isinstance(m.get("id"), str)]
        settled = _settle_membership_group(f"{person}__{org}", members)
        final_ids = [membership["id"] for membership in settled]
        references.update(dict.fromkeys([*old_ids, *final_ids], final_ids))
        placed[id(members[0])] = settled

    ordered: list[dict[str, Any]] = []
    for membership in result:
        ordered.extend(placed.get(id(membership), [membership]))
    return ordered, references


def _expand_membership_references(
    entities_by_type: dict[str, Any], references: dict[str, list[str]],
) -> None:
    """Point every ``org:hasMembership`` at the final membership ids."""
    for entities in entities_by_type.values():
        for entity in entities if isinstance(entities, list) else []:
            refs = entity.get("org:hasMembership") if isinstance(entity, dict) else None
            if refs is None:
                continue
            expanded: list[Any] = []
            for ref in refs if isinstance(refs, list) else [refs]:
                target = ref.get("@id") or ref.get("id") if isinstance(ref, dict) else ref
                expanded.extend(references.get(target, [ref]) if isinstance(target, str) else [ref])
            entity["org:hasMembership"] = _dedupe_any_list(expanded)


_IDENTITY_REFERENCE_FIELDS = {
    "id", "@id", "_person_ref", "schema:author", "org:organization",
    "org:hasMembership", "pulse:hasContribution", "pulse:contributionTo",
    "pulse:ownedBy", "pulse:owns", "org:hasUnit", "org:unitOf",
    "schema:sourceOrganization", "affiliations", "organizationId",
}


def _rewrite_identity_references(value: Any, remap: dict[str, str], *, reference: bool = False) -> Any:
    if isinstance(value, str):
        return _resolve_identity_remap(value, remap) if reference else value
    if isinstance(value, list):
        return [_rewrite_identity_references(item, remap, reference=reference) for item in value]
    if isinstance(value, dict):
        return {
            key: item if key.startswith("_source") else _rewrite_identity_references(
                item, remap, reference=key in _IDENTITY_REFERENCE_FIELDS,
            )
            for key, item in value.items()
        }
    return value


def reconcile_entity_identities(entities_by_type: dict[str, Any]) -> dict[str, str]:
    """Consolidate compatible exact Person/Organization identities in place.

    Preserve source facts, UUIDs and distinct edge records; do not infer identity
    from names or rerun membership inference. References follow replaced IDs.
    """
    remap: dict[str, str] = {}
    for bucket, normalizer, resolver, keys in (
        ("persons", normalize_person_identifiers, resolve_person_id,
         ("pulse:orcid", "pulse:infosciencePersonIdentifier", "pulse:githubUsername")),
        ("organizations", normalize_organization_identifiers, resolve_organization_id,
         ("pulse:ror", "pulse:infoscienceOrganizationIdentifier", "pulse:githubOrganizationHandle")),
    ):
        if bucket in entities_by_type:
            entities_by_type[bucket] = _merge_identity_bucket(
                _as_entity_list(entities_by_type[bucket]), normalizer, resolver, keys, remap,
            )
    membership_references: dict[str, list[str]] = {}
    if "memberships" in entities_by_type:
        entities_by_type["memberships"], membership_references = _rewrite_membership_identities(
            _as_entity_list(entities_by_type["memberships"]), remap,
        )
    _rewrite_composite_identities(_as_entity_list(entities_by_type.get("contributions")), remap)
    for bucket, entities in entities_by_type.items():
        if isinstance(entities, list):
            entities_by_type[bucket] = _rewrite_identity_references(entities, remap)
    if membership_references:
        _expand_membership_references(entities_by_type, membership_references)
    resolved = {old: _resolve_identity_remap(new, remap) for old, new in remap.items()}
    resolved.update({
        old: new[0] for old, new in membership_references.items()
        if len(new) == 1 and old != new[0]
    })
    return resolved


def normalize_late_articles(articles: list[dict[str, Any]]) -> None:
    """Give Articles added after reconciliation the strict contract's form.

    Reconciliation canonicalizes the Articles the agents produced; Articles
    added later (the hybrid discovery pass) never went through it. The
    strict shape wants `https://doi.org/10.…` DOIs and plain string author
    references, and excluded e.g. Cellpose for a bare `10.1038/…` DOI.
    """
    for article in articles:
        if not isinstance(article, dict):
            continue
        _normalize_article_identifiers(article)
        authors = article.get("schema:author")
        if isinstance(authors, list):
            article["schema:author"] = _dedupe_preserve_order([
                ref for author in authors
                if isinstance(ref := (author.get("@id") or author.get("id") if isinstance(author, dict) else author), str)
                and ref
            ])


def reconcile_reconciled_identities(reconciled: ReconciledEntities) -> dict[str, str]:
    """Reconcile late identity evidence across entities and their edge buckets."""
    normalize_late_articles(_as_entity_list(reconciled.entities.get("articles")))
    buckets = dict(reconciled.entities)
    for name in ("memberships", "contributions"):
        buckets[name] = _dedupe_any_list(
            _as_entity_list(buckets.get(name)) + getattr(reconciled, name),
        )
    remap = reconcile_entity_identities(buckets)
    for name in ("memberships", "contributions"):
        setattr(reconciled, name, buckets[name])
        if name not in reconciled.entities:
            buckets.pop(name)
    reconciled.entities = buckets
    return remap


def reconcile_assembled_identities(assembled: AssembledOutput) -> dict[str, str]:
    """Consolidate identities introduced by post-validation inference."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    types = {
        "schema:Person": "persons", "org:Organization": "organizations",
        "org:Membership": "memberships", "pulse:Contribution": "contributions",
    }
    root = assembled.root_entity
    entities = ([root] if isinstance(root, dict) else []) + assembled.related_entities
    for entity in entities:
        bucket = types.get(entity.get("type"), "other")
        buckets.setdefault(bucket, []).append(entity)
    old_root_id = root.get("id") if isinstance(root, dict) else None
    remap = reconcile_entity_identities(buckets)
    root_id = remap.get(old_root_id, old_root_id)
    assembled.related_entities = []
    for entity in (entity for bucket in buckets.values() for entity in bucket):
        if root is not None and entity.get("id") == root_id and entity.get("type") == root.get("type"):
            assembled.root_entity = entity
        else:
            assembled.related_entities.append(entity)
    return remap


def reconcile_entities(  # noqa: C901, PLR0912, PLR0915
    entities_by_type: dict[str, Any],
) -> ReconciledEntities:
    reconciled_entities: dict[str, list[dict[str, Any]]] = {
        "persons": deepcopy(_as_entity_list(entities_by_type.get("persons"))),
        "organizations": deepcopy(_as_entity_list(entities_by_type.get("organizations"))),
        "repositories": deepcopy(_as_entity_list(entities_by_type.get("repositories"))),
        "articles": deepcopy(_as_entity_list(entities_by_type.get("articles"))),
    }
    class_memberships = deepcopy(_as_entity_list(entities_by_type.get("memberships")))
    class_contributions = deepcopy(_as_entity_list(entities_by_type.get("contributions")))

    # Preserve pre-enrichment Person aliases before the historical linkage pass
    # rebuilds membership/contribution inverses. Organization merging below keeps
    # its existing lookup/debug policy.
    person_inputs = {key: value for key, value in reconciled_entities.items() if key != "organizations"}
    person_inputs.update(memberships=class_memberships, contributions=class_contributions)
    reconcile_entity_identities(person_inputs)
    for key in ("persons", "repositories", "articles"):
        reconciled_entities[key] = person_inputs[key]
    class_memberships = person_inputs["memberships"]
    class_contributions = person_inputs["contributions"]

    persons = reconciled_entities["persons"]
    organizations = reconciled_entities["organizations"]
    repositories = reconciled_entities["repositories"]
    articles = reconciled_entities["articles"]

    person_lookup: dict[str, str] = {}
    repository_lookup: dict[str, str] = {}
    link_warnings: list[str] = []

    for person in persons:
        canonical_id, id_source = resolve_person_id(person)
        person["id"] = canonical_id
        person["idSource"] = id_source
        normalize_person_identifiers(person)
        _register_person_lookup_tokens(person_lookup, person)
        email = person.get("schema:email")
        if isinstance(email, str):
            person["schema:email"] = anonymize_email(email)

    for organization in organizations:
        existing_id_source = organization.get("idSource")
        normalize_organization_identifiers(organization)
        canonical_id, id_source = resolve_organization_id(organization)
        organization["id"] = canonical_id
        organization["idSource"] = id_source
        if isinstance(existing_id_source, str) and existing_id_source != id_source:
            link_warnings.append(
                (
                    "Organization ID hierarchy override during reconciliation: "
                    f"name={organization.get('schema:name')}, "
                    f"from={existing_id_source}, to={id_source}, id={canonical_id}"
                ),
            )

    for repository in repositories:
        _normalize_repository_identifiers(repository)
        canonical_id, id_source = resolve_repository_id(repository)
        repository["id"] = canonical_id
        repository["idSource"] = id_source
        _register_repository_lookup_tokens(repository_lookup, repository)

    for article in articles:
        _normalize_article_identifiers(article)
        canonical_id, id_source = resolve_article_id(article)
        article["id"] = canonical_id
        article["idSource"] = id_source

    organizations, organization_id_remap, merged_group_count, merged_entity_count = (
        _merge_equivalent_organizations(organizations)
    )
    reconciled_entities["organizations"] = organizations
    _apply_org_remap_to_entities(
        organizations=organizations,
        repositories=repositories,
        articles=articles,
        persons=persons,
        memberships=class_memberships,
        org_id_remap=organization_id_remap,
    )

    _ensure_github_org_units_for_repository_owners(
        organizations=organizations,
        repositories=repositories,
    )
    organization_lookup, token_collision_records = _build_organization_lookup_with_collisions(
        organizations,
    )
    if token_collision_records:
        token_collision_samples = token_collision_records[:DEBUG_SAMPLE_LIMIT]
        sample_text = "; ".join(
            (
                f"token='{sample['token']}' preferred={sample['preferred_id']} "
                f"alternate={sample['alternate_id']}"
            )
            for sample in token_collision_samples
        )
        link_warnings.append(
            (
                "Ambiguous organization lookup tokens detected during reconciliation: "
                f"count={len(token_collision_records)}. "
                "Preferred ROR-backed canonical organizations when available. "
                f"Samples: {sample_text}"
            ),
        )

    link_warnings.extend(
        _prune_unresolved_organization_hierarchy_links(
            organizations=organizations,
            organization_lookup=organization_lookup,
        ),
    )

    for repository in repositories:
        repository_id = repository["id"]
        author_refs_value = repository.get("schema:author")
        author_refs: list[Any]
        if isinstance(author_refs_value, list):
            author_refs = author_refs_value
        else:
            fallback_authors = repository.get("authors")
            author_refs = fallback_authors if isinstance(fallback_authors, list) else []

        canonical_authors: list[str] = []
        unresolved_author_refs: list[str] = []
        for author_ref in author_refs:
            canonical_author = _resolve_lookup_token(person_lookup, author_ref)
            if canonical_author is None:
                if _resolve_lookup_token(organization_lookup, author_ref) is not None:
                    continue
                link_warnings.append(
                    (
                        "Orphan person reference from repository author list: "
                        f"repo={repository_id}, author={author_ref}"
                    ),
                )
                if isinstance(author_ref, str) and author_ref:
                    unresolved_author_refs.append(author_ref)
                continue
            canonical_authors.append(canonical_author)

        canonical_authors = _dedupe_preserve_order(canonical_authors)
        repository["schema:author"] = canonical_authors
        if "authors" in repository:
            repository["authors"] = list(canonical_authors)

        owned_by = repository.get("pulse:ownedBy")
        if isinstance(owned_by, str):
            canonical_owner = _resolve_lookup_token(person_lookup, owned_by) or _resolve_lookup_token(
                organization_lookup,
                owned_by,
            )
            if canonical_owner is None:
                link_warnings.append(
                    (
                        "Orphan owner reference from repository: "
                        f"repo={repository_id}, owner={owned_by}"
                    ),
                )
            else:
                repository["pulse:ownedBy"] = canonical_owner

        fork_of = repository.get("pulse:isForkOf")
        if isinstance(fork_of, str):
            canonical_fork_of = _resolve_lookup_token(repository_lookup, fork_of)
            if canonical_fork_of is None:
                link_warnings.append(
                    (
                        "Orphan repository fork reference: "
                        f"repo={repository_id}, fork={fork_of}"
                    ),
                )
            else:
                repository["pulse:isForkOf"] = canonical_fork_of

    for article in articles:
        article_id = article["id"]
        author_refs_value = article.get("schema:author")
        if isinstance(author_refs_value, list):
            canonical_article_authors: list[str] = []
            for author_ref in author_refs_value:
                canonical_author = _resolve_lookup_token(person_lookup, author_ref)
                if canonical_author is None:
                    link_warnings.append(
                        (
                            "Orphan person reference from article author list: "
                            f"article={article_id}, author={author_ref}"
                        ),
                    )
                    continue
                canonical_article_authors.append(canonical_author)
            article["schema:author"] = _dedupe_preserve_order(canonical_article_authors)

        source_org_ref = article.get("schema:sourceOrganization")
        if isinstance(source_org_ref, str):
            canonical_source_org = _resolve_lookup_token(organization_lookup, source_org_ref)
            if canonical_source_org is None:
                link_warnings.append(
                    (
                        "Orphan organization reference from article source organization: "
                        f"article={article_id}, organization={source_org_ref}"
                    ),
                )
            else:
                article["schema:sourceOrganization"] = canonical_source_org

    for person in persons:
        person_id = person["id"]
        affiliations = person.get("affiliations")
        canonical_affiliations: list[str] = []
        if isinstance(affiliations, list):
            for affiliation in affiliations:
                affiliation_ref = _extract_affiliation_reference(affiliation)
                canonical_affiliation = _resolve_lookup_token(organization_lookup, affiliation_ref)
                if canonical_affiliation is None:
                    if isinstance(affiliation_ref, str):
                        link_warnings.append(
                            (
                                "Orphan organization reference from person affiliation: "
                                f"person={person_id}, affiliation={affiliation_ref}"
                            ),
                        )
                    continue
                canonical_affiliations.append(canonical_affiliation)
            person["affiliations"] = _dedupe_preserve_order(canonical_affiliations)

        owns_refs = person.get("pulse:owns")
        if isinstance(owns_refs, list):
            canonical_owns: list[str] = []
            for owned_repo in owns_refs:
                canonical_repo_id = _resolve_lookup_token(repository_lookup, owned_repo)
                if canonical_repo_id is not None:
                    canonical_owns.append(canonical_repo_id)
                    continue
                # When the user/organization flow skips per-repo
                # materialisation (`V2_EXPAND_OWNED_REPOS=false`) the
                # owned-repo refs won't resolve in `repository_lookup`
                # because the entities don't exist in this graph. Keep
                # them as stable external IRIs (github URLs) so
                # consumers can still see what the user/org owns,
                # rather than silently dropping the relation.
                if isinstance(owned_repo, str) and owned_repo:
                    if owned_repo.startswith(("http://", "https://")):
                        canonical_owns.append(owned_repo)
                    elif "/" in owned_repo:
                        canonical_owns.append(f"https://github.com/{owned_repo}")
                    else:
                        link_warnings.append(
                            (
                                "Orphan repository ownership reference from person: "
                                f"person={person_id}, repository={owned_repo}"
                            ),
                        )
            person["pulse:owns"] = _dedupe_preserve_order(canonical_owns)

    organization_ids = {
        organization["id"]
        for organization in organizations
        if isinstance(organization.get("id"), str)
    }
    owned_repository_ids_by_org: dict[str, list[str]] = defaultdict(list)
    for repository in repositories:
        repository_id = repository.get("id")
        owner_ref = repository.get("pulse:ownedBy")
        if not isinstance(repository_id, str) or not repository_id:
            continue
        if not isinstance(owner_ref, str) or not owner_ref:
            continue
        canonical_owner = _resolve_lookup_token(organization_lookup, owner_ref)
        if (
            isinstance(canonical_owner, str)
            and canonical_owner in organization_ids
        ):
            owned_repository_ids_by_org[canonical_owner].append(repository_id)

    # NOTE: Ownership propagation from GitHub org-account units to canonical
    # parent organizations is intentionally disabled. `pulse:owns` should reflect
    # only direct repository owners resolved from `repository.pulse:ownedBy`.
    #
    # If needed in the future, re-enable propagation only for strict same-handle
    # parent/child pairs and with explicit semantic approval.

    for organization in organizations:
        organization_id = organization["id"]
        github_handle = _organization_github_handle(organization)
        # Refs from materialised repositories (the historical source).
        materialised_owns = list(owned_repository_ids_by_org.get(organization_id, []))
        # Refs the org_agent stamped from `github_org["repositories"]`
        # or the context's `repositories` list. When the user/org flow
        # skipped per-repo expansion (`V2_EXPAND_OWNED_REPOS=false`) the
        # materialised list will be empty but the agent-supplied list
        # holds the `<owner>/<repo>` strings — keep them as canonical
        # github IRIs so consumers can still traverse what's owned.
        existing_owns = organization.get("pulse:owns")
        external_owns: list[str] = []
        if isinstance(existing_owns, list):
            for value in existing_owns:
                if not isinstance(value, str) or not value:
                    continue
                if value.startswith(("http://", "https://")):
                    external_owns.append(value)
                elif "/" in value:
                    external_owns.append(f"https://github.com/{value}")
        if not isinstance(github_handle, str) or not github_handle:
            # Without a GitHub handle on the org we can't be sure the
            # external refs really belong here, so we drop them. The
            # materialised-only path remains.
            organization["pulse:owns"] = _dedupe_preserve_order(materialised_owns)
            continue
        organization["pulse:owns"] = _dedupe_preserve_order(
            materialised_owns + external_owns,
        )

    persons_index = {
        p["id"]: p for p in persons if isinstance(p.get("id"), str)
    }
    organizations_index = {
        o["id"]: o for o in organizations if isinstance(o.get("id"), str)
    }
    memberships, _covered_membership_pairs, class_membership_warnings = _normalize_membership_entities(
        class_memberships,
        person_lookup=person_lookup,
        organization_lookup=organization_lookup,
        persons_by_id=persons_index,
        organizations_by_id=organizations_index,
    )
    link_warnings.extend(class_membership_warnings)

    contributions, _covered_contribution_pairs, class_contribution_warnings = _normalize_contribution_entities(
        class_contributions,
        person_lookup=person_lookup,
        repository_lookup=repository_lookup,
    )
    link_warnings.extend(class_contribution_warnings)

    membership_ids_by_person: dict[str, list[str]] = {}
    for membership in memberships:
        membership_id = membership["id"]
        person_id = membership.get("_person_ref")
        if person_id is None:
            continue
        membership_ids_by_person.setdefault(person_id, []).append(membership_id)

    contribution_ids_by_person: dict[str, list[str]] = {}
    for contribution in contributions:
        contribution_id = contribution["id"]
        person_id = contribution.get("schema:author")
        if person_id is None:
            continue
        contribution_ids_by_person.setdefault(person_id, []).append(contribution_id)

    for person in persons:
        person_id = person["id"]
        person["org:hasMembership"] = _dedupe_preserve_order(
            membership_ids_by_person.get(person_id, []),
        )
        person["pulse:hasContribution"] = _dedupe_preserve_order(
            contribution_ids_by_person.get(person_id, []),
        )

    _strip_organization_lookup_fields(organizations)

    link_warnings.extend(_detect_repository_fork_cycles(repositories))
    org_remap_entries = [
        {"from": source_id, "to": target_id}
        for source_id, target_id in sorted(organization_id_remap.items())
        if source_id != target_id
    ]
    reconciliation_debug = {
        "merged_group_count": merged_group_count,
        "merged_entity_count": merged_entity_count,
        "org_remap_count": len(org_remap_entries),
        "org_remap_sample": org_remap_entries[:DEBUG_SAMPLE_LIMIT],
        "token_collision_count": len(token_collision_records),
        "token_collision_sample": token_collision_records[:DEBUG_SAMPLE_LIMIT],
    }
    return ReconciledEntities(
        entities=reconciled_entities,
        memberships=memberships,
        contributions=contributions,
        link_warnings=_dedupe_preserve_order(link_warnings),
        reconciliation_debug=reconciliation_debug,
    )
