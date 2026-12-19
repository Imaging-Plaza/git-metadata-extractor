"""Deterministic ownership validation and inference for assembled output.

Three independent passes, all pure-function, no LLM, no network:

1. **Type check** (`validate_ownership`) — only `schema:Person` and
   `org:Organization` entities may carry `pulse:owns`. If any other entity
   type has `pulse:owns`, the field is stripped.
2. **GitHub-handle check** (`validate_ownership`) — for every `pulse:owns`
   entry that points at a `https://github.com/<owner>/<repo>` URL,
   `<owner>` must match the source entity's GitHub handle (Person:
   `pulse:githubUsername`; Organization: `pulse:githubOrganizationHandle`).
   Mismatched entries are dropped.
3. **Owner inference** (`infer_owners`) — for every Repository entity, parse
   the `<owner>` segment from `pulse:githubRepositoryHandle` or its `id`
   URL, find the matching Person/Organization by handle, and stamp both
   sides of the relationship: `pulse:ownedBy` on the repo and the repo's id
   into the entity's `pulse:owns`. Only fills gaps — never overwrites an
   existing populated `pulse:ownedBy` value.

Run all three between `apply_link_pruning_to_assembled_output` and
`build_jsonld_output` so SHACL sees the cleaned-up output.
"""
from __future__ import annotations

import asyncio
import os
import re
from copy import deepcopy
from functools import lru_cache
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from git_metadata_extractor.canonicalization.github import (
    canonical_account_reference,
    github_account_iri,
    github_org_iri,
    parse_github_org_iri,
)
from git_metadata_extractor.canonicalization.github_ror_identity import (
    SAME,
    UNIT,
    UNRELATED,
    Relation,
    RorNames,
    acronym_supported,
    classify_github_organization,
    ror_names,
    ror_names_from_record,
    ror_record_snapshot,
)
from git_metadata_extractor.canonicalization.organization_evidence import (
    organization_name_matches,
    organization_website_matches,
)
from git_metadata_extractor.mapping import load_mapping, load_policy
from git_metadata_extractor.pipeline.stages.models import (
    AssembledOutput,
    ReconciledEntities,
)
from git_metadata_extractor.pipeline.stages.prune_dangling_refs import INTERNAL_OWNS_KEY
from git_metadata_extractor.pipeline.stages.reconciliation import (
    _merge_identity_payload,
    _rewrite_composite_identities,
    _rewrite_identity_references,
)

OWNS_KEY = "pulse:owns"
OWNERS_BY_TYPE: dict[str, str] = {
    "schema:Person": "pulse:githubUsername",
    "org:Organization": "pulse:githubOrganizationHandle",
}


def _extract_github_owner_from_url(value: Any) -> str | None:
    """Return `<owner>` for `https://github.com/<owner>/<repo>`, else `None`.

    Non-github URLs and malformed paths return `None` so the caller can skip
    validation rather than raising.
    """
    if isinstance(value, dict):
        value = value.get("@id") or value.get("id")
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate:
        return None
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() != "github.com":
        return None
    parts = [segment for segment in parsed.path.split("/") if segment]
    if len(parts) < 2:
        return None
    return parts[0]


def _entity_owner_handle(entity: dict[str, Any]) -> str | None:
    """Return the BARE GitHub handle of the entity, regardless of whether
    the persisted property stores the canonical URL form
    (``https://github.com/<handle>``) or a legacy bare handle. The bare
    form is what's compared against the owner extracted from a
    repository URL by `_extract_github_owner_from_url`."""
    handle_field = OWNERS_BY_TYPE.get(entity.get("type") or "")
    if handle_field is None:
        return None

    def _to_bare(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        candidate = value.strip()
        if not candidate:
            return None
        if candidate.startswith(("http://", "https://")):
            # Reuse the URL parser to extract the first path segment.
            parsed = urlparse(candidate)
            if parsed.netloc.lower() != "github.com":
                return None
            parts = [segment for segment in parsed.path.split("/") if segment]
            if not parts:
                return None
            return parts[0].lower()
        return candidate.lower()

    handle = _to_bare(entity.get(handle_field))
    if handle:
        return handle
    identifiers = entity.get("identifiers")
    if isinstance(identifiers, dict):
        nested = _to_bare(identifiers.get(handle_field))
        if nested:
            return nested
    return None


def _entity_label(entity: dict[str, Any]) -> str:
    return (
        (entity.get("id") if isinstance(entity.get("id"), str) else None)
        or (entity.get("schema:name") if isinstance(entity.get("schema:name"), str) else None)
        or "<unknown entity>"
    )


def _filter_owns_for_entity(
    entity: dict[str, Any],
) -> tuple[list[Any], list[str]]:
    """Return (kept_owns, warnings) after applying the github-handle check."""
    raw_owns = entity.get(OWNS_KEY)
    if not isinstance(raw_owns, list):
        return [], []
    handle = _entity_owner_handle(entity)
    label = _entity_label(entity)

    kept: list[Any] = []
    warnings: list[str] = []
    for entry in raw_owns:
        owner_in_url = _extract_github_owner_from_url(entry)
        if owner_in_url is None:
            # Not a github URL we can validate — preserve verbatim.
            kept.append(entry)
            continue
        if handle is None:
            # No handle on the source entity — can't validate.
            kept.append(entry)
            continue
        if owner_in_url.lower() == handle:
            kept.append(entry)
            continue
        target = entry.get("@id") or entry.get("id") if isinstance(entry, dict) else entry
        warnings.append(
            f"Dropped pulse:owns entry on {label}: repository {target} owner "
            f"'{owner_in_url}' does not match entity handle '{handle}'.",
        )
    return kept, warnings


def _apply_owns_check(
    entity: dict[str, Any],
    warnings: list[str],
) -> None:
    """In-place mutation of `entity` enforcing both ownership rules."""
    if OWNS_KEY not in entity:
        return
    entity_type = entity.get("type")
    if entity_type not in OWNERS_BY_TYPE:
        warnings.append(
            f"Stripped pulse:owns from {_entity_label(entity)}: entity type "
            f"'{entity_type}' is not Person or Organization.",
        )
        entity[OWNS_KEY] = None
        return
    kept, entity_warnings = _filter_owns_for_entity(entity)
    warnings.extend(entity_warnings)
    entity[OWNS_KEY] = kept if kept else None


def validate_ownership(
    assembled: AssembledOutput,
) -> tuple[AssembledOutput, list[str]]:
    """Return a copy of `assembled` with invalid `pulse:owns` entries dropped."""
    warnings: list[str] = []

    new_root: dict[str, Any] | None = None
    if isinstance(assembled.root_entity, dict):
        new_root = deepcopy(assembled.root_entity)
        _apply_owns_check(new_root, warnings)

    new_related: list[dict[str, Any]] = []
    for entity in assembled.related_entities:
        if not isinstance(entity, dict):
            new_related.append(entity)
            continue
        cloned = deepcopy(entity)
        _apply_owns_check(cloned, warnings)
        new_related.append(cloned)

    # Second pass: enforce inverse consistency on `pulse:owns`. When a
    # repo's `pulse:ownedBy` points at one Org but a DIFFERENT Org
    # (typically the same legal entity, dual-identity: github-handle
    # Org + ROR Org) carries the repo in its `pulse:owns`, drop the
    # spurious entry. Production audit (ENAC-CNPA, 171 cases) showed
    # the ROR-side Org keeping `pulse:owns: [repo]` while the repo
    # only pointed back to the github-side Org — a broken inverse
    # relationship that confuses downstream consumers.
    _enforce_owns_inverse_consistency(new_root, new_related, warnings)

    return (
        AssembledOutput(
            root_entity=new_root if new_root is not None else assembled.root_entity,
            related_entities=new_related,
            excluded_entities=list(assembled.excluded_entities),
            warnings=list(assembled.warnings),
        ),
        warnings,
    )


def _enforce_owns_inverse_consistency(
    root: dict[str, Any] | None,
    related: list[dict[str, Any]],
    warnings: list[str],
) -> None:
    """Drop `pulse:owns` entries whose repo's `pulse:ownedBy` points elsewhere."""

    candidates: list[dict[str, Any]] = []
    if isinstance(root, dict):
        candidates.append(root)
    candidates.extend(e for e in related if isinstance(e, dict))

    # Build repo_id → ownedBy target lookup.
    repo_owned_by: dict[str, str] = {}
    for entity in candidates:
        if entity.get("type") != REPOSITORY_TYPE:
            continue
        repo_id = entity.get("id")
        if not isinstance(repo_id, str) or not repo_id:
            continue
        owned_by = entity.get(OWNED_BY_KEY)
        if isinstance(owned_by, dict):
            target = owned_by.get("@id")
            if isinstance(target, str) and target:
                repo_owned_by[repo_id] = target
        elif isinstance(owned_by, str) and owned_by.startswith(("http://", "https://", "urn:")):
            repo_owned_by[repo_id] = owned_by

    # For each org/person carrying `pulse:owns`, drop entries whose
    # repo points at a different `pulse:ownedBy`.
    for entity in candidates:
        owns = entity.get(OWNS_KEY)
        if not isinstance(owns, list) or not owns:
            continue
        entity_id = entity.get("id")
        if not isinstance(entity_id, str) or not entity_id:
            continue
        kept: list[Any] = []
        for entry in owns:
            target = entry.get("@id") if isinstance(entry, dict) else entry
            if not isinstance(target, str) or not target:
                kept.append(entry)
                continue
            actual_owner = repo_owned_by.get(target)
            if actual_owner is None:
                # Repo not present in the graph or has no ownedBy — keep,
                # we have no signal to refute the claim.
                kept.append(entry)
                continue
            if actual_owner == entity_id:
                kept.append(entry)
                continue
            warnings.append(
                f"Dropped pulse:owns entry on {entity_id} → {target}: repo's "
                f"pulse:ownedBy points at {actual_owner!r}, not at this entity "
                "(dual-identity org with broken inverse).",
            )
        entity[OWNS_KEY] = kept if kept else None


REPOSITORY_TYPE = "schema:SoftwareSourceCode"
OWNED_BY_KEY = "pulse:ownedBy"
REPO_HANDLE_KEY = "pulse:githubRepositoryHandle"


#: An `<owner>/<repo>` handle needs both segments; one segment is an
#: owner-only reference and not a repository handle at all.
_MIN_REPO_HANDLE_SEGMENTS = 2


def _extract_owner_from_repo_handle(handle: Any) -> str | None:
    """Return the `<owner>` segment of a repository handle, else `None`.

    Accepts both forms that actually occur in the graph. The 120-URL baseline
    corpus carries `pulse:githubRepositoryHandle` as a full URL on 90 of 95
    repositories and as bare `<owner>/<repo>` on the other 5:

        https://github.com/LIONS-EPFL/ELLE   ->  LIONS-EPFL
        HippolyteKarakostas/galaxy2galaxy    ->  HippolyteKarakostas

    Only the bare form used to be handled, so a URL returned the scheme
    fragment `'https:'` — `"https://…".split("/", 1)[0]`. That value became a
    synthesized Person's `pulse:githubUsername`, failed its pattern, got the
    Person excluded by strict validation, orphaned the repository's
    `schema:author`, and left the array empty for SHACL to reject. One defect,
    46 occurrences, seven warning kinds. See
    `tests/v2/corpus/BASELINE_FINDINGS.md`.

    Parsing the path rather than stripping known prefixes keeps this correct
    for any host, which matters because GitLab handles are coming.
    """
    if not isinstance(handle, str):
        return None
    candidate = handle.strip()
    if not candidate:
        return None
    # urlparse puts a bare `owner/repo` entirely in `.path`, so one code path
    # serves both forms. Empty segments absorb doubled slashes.
    segments = [segment for segment in urlparse(candidate).path.split("/") if segment]
    if len(segments) < _MIN_REPO_HANDLE_SEGMENTS:
        return None
    return segments[0].strip() or None


def _owner_handle_for_repo_original_case(entity: dict[str, Any]) -> str | None:
    """Return the repo's github `<owner>` preserving the user's chosen case.

    Used when the handle is stamped onto new entities (e.g. a synthesized
    Person stub) where canonical casing matters for the resulting URL/name.
    """
    owner = _extract_owner_from_repo_handle(entity.get(REPO_HANDLE_KEY))
    if owner:
        return owner
    identifiers = entity.get("identifiers")
    if isinstance(identifiers, dict):
        owner = _extract_owner_from_repo_handle(identifiers.get(REPO_HANDLE_KEY))
        if owner:
            return owner
    return _extract_github_owner_from_url(entity.get("id") or entity.get("@id"))


def _owner_handle_for_repo(entity: dict[str, Any]) -> str | None:
    """Best-effort owner-handle lookup for a Repository entity (lower-cased).

    Lower-cased so it can match the index built by
    `_index_owners_and_orgs_by_handle`. For inserts that need canonical case,
    use `_owner_handle_for_repo_original_case`.
    """
    owner = _owner_handle_for_repo_original_case(entity)
    return owner.lower() if owner else None


def _index_owners(entities: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Build a `handle.lower() -> entity` map for Person/Organization entities.

    When multiple entities advertise the same github handle (the
    typical case after reconciliation copies `pulse:githubOrganizationHandle`
    onto both the github-side Org and its ROR counterpart), prefer the
    one whose `id` is the canonical github URL. The github-side entity
    IS the direct owner of the repository; the ROR-side entity is an
    indirect/legal-entity parent linked via `org:hasUnit`. Production
    audit (Bug J, 165 cases on ENAC-CNPA et al.) showed `infer_owners`
    sometimes picking the ROR Org as the indexed owner, which then
    re-stamped `pulse:owns: [repo]` on the ROR side after
    `validate_ownership` had already cleaned it — leaving the inverse
    broken in the final graph.
    """
    index: dict[str, dict[str, Any]] = {}
    for entity in entities:
        if not isinstance(entity, dict):
            continue
        handle = _entity_owner_handle(entity)
        if not handle:
            continue
        current = index.get(handle)
        if current is None:
            index[handle] = entity
            continue
        # Tie-break: prefer the github-URL-IRI entity over a ROR-IRI
        # entity for the same handle.
        if _id_is_github_url(entity) and not _id_is_github_url(current):
            index[handle] = entity
    return index


def _id_is_github_url(entity: dict[str, Any]) -> bool:
    """Return True when the entity's `id` is a `https://github.com/...` URL."""
    iid = entity.get("id") or entity.get("@id")
    return isinstance(iid, str) and iid.startswith(("https://github.com/", "http://github.com/"))


def _add_to_owns(entity: dict[str, Any], repo_id: str) -> bool:
    """Append `{"@id": repo_id}` to `entity[OWNS_KEY]` (deduped). Returns True if added."""
    existing = entity.get(OWNS_KEY)
    if existing is None or existing == []:
        entity[OWNS_KEY] = [{"@id": repo_id}]
        return True
    if not isinstance(existing, list):
        # Shouldn't happen post-validate_ownership, but be defensive.
        return False
    for entry in existing:
        if isinstance(entry, dict) and entry.get("@id") == repo_id:
            return False
        if isinstance(entry, str) and entry == repo_id:
            return False
    existing.append({"@id": repo_id})
    return True


def infer_owners(
    assembled: AssembledOutput,
) -> tuple[AssembledOutput, list[str]]:
    """Stamp the deterministic owner relationship in both directions.

    For each `schema:SoftwareSourceCode` entity:
    - Parse the GitHub owner from `pulse:githubRepositoryHandle` or `id`.
    - If a Person/Organization with the matching `pulse:githubUsername` /
      `pulse:githubOrganizationHandle` exists in the graph, set
      `pulse:ownedBy` on the repo (only when currently null/missing) and add
      the repo's `id` to that entity's `pulse:owns`.

    Returns a copy of `assembled` with the relationships stamped, plus a list
    of human-readable warnings reporting each inferred link.
    """
    new_root: dict[str, Any] | None = (
        deepcopy(assembled.root_entity)
        if isinstance(assembled.root_entity, dict)
        else None
    )
    new_related: list[Any] = [
        deepcopy(entity) if isinstance(entity, dict) else entity
        for entity in assembled.related_entities
    ]
    new_candidates: list[dict[str, Any]] = []
    if new_root is not None:
        new_candidates.append(new_root)
    new_candidates.extend(e for e in new_related if isinstance(e, dict))

    owner_index = _index_owners(new_candidates)
    warnings: list[str] = []

    for entity in new_candidates:
        if entity.get("type") != REPOSITORY_TYPE:
            continue
        repo_id = entity.get("id")
        if not isinstance(repo_id, str) or not repo_id:
            continue
        owner_handle = _owner_handle_for_repo(entity)
        if owner_handle is None:
            continue
        owner_entity = owner_index.get(owner_handle)
        if owner_entity is None:
            continue
        owner_id = owner_entity.get("id")
        if not isinstance(owner_id, str) or not owner_id:
            continue

        # Stamp the inverse direction on the repo (only fill the gap).
        # A bare-login string (e.g. "AlexanderBaltaian") emitted by the
        # repository agent is treated as missing — the JSON-LD context
        # types `pulse:ownedBy` as `@id`, so a bare token resolves to a
        # `<file:///CWD/{token}>` URI under SHACL. Only IRI-shaped values
        # are kept.
        existing_owned_by = entity.get(OWNED_BY_KEY)
        existing_is_bare_handle = (
            isinstance(existing_owned_by, str)
            and bool(existing_owned_by)
            and not existing_owned_by.startswith(("http://", "https://", "urn:"))
        )
        if existing_owned_by in (None, "", {}) or existing_is_bare_handle:
            entity[OWNED_BY_KEY] = {"@id": owner_id}
            warnings.append(
                f"Inferred pulse:ownedBy on {repo_id} → {owner_id} "
                f"(handle '{owner_handle}').",
            )
        elif (
            isinstance(existing_owned_by, dict)
            and existing_owned_by.get("@id") == owner_id
        ) or existing_owned_by == owner_id:
            # Already correct; nothing to do.
            pass
        else:
            warnings.append(
                f"pulse:ownedBy on {repo_id} already set to "
                f"{existing_owned_by!r}; not overwriting with inferred {owner_id}.",
            )

        if _add_to_owns(owner_entity, repo_id):
            warnings.append(
                f"Inferred pulse:owns on {owner_id} → {repo_id} "
                f"(handle '{owner_handle}').",
            )

    # Normalize explicit owner references for downstream validation and pruning.
    # A GitHub profile URL alone does not establish the account type.
    for entity in new_candidates:
        if entity.get("type") != REPOSITORY_TYPE:
            continue
        value = entity.get(OWNED_BY_KEY)
        if not isinstance(value, str) or not value:
            continue
        if value.startswith(("http://", "https://", "urn:")):
            entity[OWNED_BY_KEY] = {"@id": canonical_account_reference(value)}
        else:
            entity[OWNED_BY_KEY] = {
                "@id": github_account_iri(value) or f"https://github.com/{value.lower()}",
            }

    return (
        AssembledOutput(
            root_entity=new_root if new_root is not None else assembled.root_entity,
            related_entities=new_related,
            excluded_entities=list(assembled.excluded_entities),
            warnings=list(assembled.warnings),
        ),
        warnings,
    )


ORGANIZATION_TYPE = "org:Organization"
ROR_IDENTIFIER_KEY = "pulse:ror"
UNIT_OF_KEY = "org:unitOf"
HAS_UNIT_KEY = "org:hasUnit"

# Common acronym/short-form anchors that organizations use to refer to a
# parent. We treat the parent's `schema:name` (or any token in it) as a
# candidate alias when matching against the github org's name/handle.
_TOKEN_PATTERN = re.compile(r"[A-Za-z]{2,}")


def _entity_ror_id(entity: dict[str, Any]) -> str | None:
    """Return the ROR id for an organization, or None."""
    direct = entity.get(ROR_IDENTIFIER_KEY)
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    identifiers = entity.get("identifiers")
    if isinstance(identifiers, dict):
        nested = identifiers.get(ROR_IDENTIFIER_KEY)
        if isinstance(nested, str) and nested.strip():
            return nested.strip()
    schema_id = entity.get("schema:identifier")
    if isinstance(schema_id, str) and schema_id.strip().startswith("https://ror.org/"):
        return schema_id.strip()
    if isinstance(entity.get("id"), str) and entity["id"].startswith("https://ror.org/"):
        return entity["id"]
    return None


def _bare_github_handle(value: str) -> str:
    """v3.0.0: `pulse:githubOrganizationHandle` is stored as the canonical
    `https://github.com/<handle>` URL. ROR queries and handle comparisons
    need the *bare* handle — feeding the URL to the ROR API 500s it, and
    tokenising the URL pollutes the overlap score. Accepts URL or bare;
    returns the lowercased bare handle."""
    bare = parse_github_org_iri(value)
    return (bare or value.strip()).lower()


def _entity_github_org_handle(entity: dict[str, Any]) -> str | None:
    """Return the bare github organization handle (lowercased), or None."""
    direct = entity.get("pulse:githubOrganizationHandle")
    if isinstance(direct, str) and direct.strip():
        return _bare_github_handle(direct)
    identifiers = entity.get("identifiers")
    if isinstance(identifiers, dict):
        nested = identifiers.get("pulse:githubOrganizationHandle")
        if isinstance(nested, str) and nested.strip():
            return _bare_github_handle(nested)
    return None


def _name_aliases(value: Any) -> set[str]:
    """Extract lowercase alphabetic tokens (≥2 chars) from a name string."""
    if not isinstance(value, str):
        return set()
    return {match.group(0).lower() for match in _TOKEN_PATTERN.finditer(value)}


def _handle_aliases(handle: str) -> set[str]:
    """Tokenize a github handle by splitting on `-` and `_`."""
    return {part.lower() for part in re.split(r"[-_]+", handle) if len(part) >= 2}


def _set_unit_of(child: dict[str, Any], parent_id: str) -> bool:
    """Set `org:unitOf` on child only if currently empty. Returns True if set.

    `org:unitOf` is a list of parent IDs (multi-parent allowed by SHACL). This
    helper preserves the historical "never overwrite an existing value"
    semantics: it only stamps when the list is empty / missing / null.
    """
    existing = child.get(UNIT_OF_KEY)
    if existing in (None, "", {}, []):
        child[UNIT_OF_KEY] = [parent_id]
        return True
    if isinstance(existing, list):
        for entry in existing:
            if (isinstance(entry, dict) and entry.get("@id") == parent_id) or entry == parent_id:
                return False
        return False
    if (isinstance(existing, dict) and existing.get("@id") == parent_id) or existing == parent_id:
        return False
    return False


def _add_to_has_unit(parent: dict[str, Any], child_id: str) -> bool:
    """Append child_id to `org:hasUnit` (deduped). Returns True if added."""
    existing = parent.get(HAS_UNIT_KEY)
    if existing is None or existing == []:
        parent[HAS_UNIT_KEY] = [child_id]
        return True
    if not isinstance(existing, list):
        return False
    for entry in existing:
        if isinstance(entry, dict) and entry.get("@id") == child_id:
            return False
        if isinstance(entry, str) and entry == child_id:
            return False
    existing.append(child_id)
    return True


# --------------------------------------------------------------------------
# A GitHub organization matched to a ROR record is either that organization
# (github.com/SwissDataScienceCenter is the Swiss Data Science Center) or a
# unit of it (github.com/epfl-dlab is a lab of EPFL). `github_ror_identity`
# decides which; the helpers below act on the decision.
# --------------------------------------------------------------------------

GITHUB_HANDLE_KEY = "pulse:githubOrganizationHandle"
GITHUB_FOLLOWERS_KEY = "pulse:githubOrgFollowers"
#: The decision, stamped where it was taken: {handle, ror, relation, reason}.
GITHUB_ROR_RELATION_KEY = "_github_ror_relation"
#: The ROR record behind an organization's identity (`ror_record_snapshot`).
ROR_MATCH_KEY = "_ror_match"
#: The ROR record a GitHub organization is a unit of, left by the org agent.
ROR_PARENT_CANDIDATE_KEY = "_ror_parent_candidate"


@lru_cache(maxsize=1)
def _github_profile_fields() -> tuple[str, ...]:
    """Internal fields read from a GitHub organization profile (display name,
    website, description, follower count...). They describe the GitHub
    account, so they go wherever its handle goes."""
    return (*load_mapping("github.organization").internal_fields, "_profile_readme")


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def _ref_id(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("@id") or value.get("id")
    return value if isinstance(value, str) and value else None


def _empty(value: Any) -> bool:
    return value is None or value in ("", [], {})


def _github_display_name(entity: dict[str, Any]) -> str | None:
    value = entity.get("_github_name")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _raw_github_handle(entity: dict[str, Any]) -> str | None:
    """The handle as stored (URL or bare, original case)."""
    value = entity.get(GITHUB_HANDLE_KEY)
    if not isinstance(value, str) or not value.strip():
        identifiers = entity.get("identifiers")
        value = identifiers.get(GITHUB_HANDLE_KEY) if isinstance(identifiers, dict) else None
    return value.strip() if isinstance(value, str) and value.strip() else None


def _relation_stamp(handle: str, ror_id: str, relation: Relation) -> dict[str, str]:
    return {
        "handle": handle.casefold(),
        "ror": ror_id,
        "relation": relation.kind,
        "reason": relation.reason,
    }


def _ror_names_of_entity(entity: dict[str, Any], *, exclude: list[Any]) -> RorNames:
    """The registry names of a ROR-identified organization entity.

    The record snapshot the org agent stamped is exact. Without one, the
    entity's own name, aliases and acronyms stand in; ``exclude`` removes the
    GitHub handle and display name, which the agent lists among the aliases
    as the text it searched with.
    """
    snapshot = entity.get(ROR_MATCH_KEY)
    if isinstance(snapshot, dict) and snapshot.get("id") == _entity_ror_id(entity):
        return ror_names_from_record(snapshot)
    return ror_names(
        names=[
            entity.get("schema:name"),
            *_as_list(entity.get("_aliases")),
            *_as_list(entity.get("aliases")),
            *_as_list(entity.get("_labels")),
            *_as_list(entity.get("labels")),
        ],
        acronyms=[*_as_list(entity.get("_acronyms")), *_as_list(entity.get("acronyms"))],
        links=_as_list(entity.get("_ror_links")),
        exclude=[value for value in exclude if value],
    )


def _classify_github_entity(github_org: dict[str, Any], ror: RorNames) -> Relation:
    """Classify a GitHub organization entity against a ROR record's names."""
    return classify_github_organization(
        handle=_raw_github_handle(github_org) or _entity_github_org_handle(github_org),
        ror=ror,
        display_name=_github_display_name(github_org) or github_org.get("schema:name"),
        description=github_org.get("_description"),
        website=github_org.get("_blog"),
        location=github_org.get("_location"),
    )


def _carried_github_relation(entity: dict[str, Any]) -> Relation | None:
    """How a ROR-identified organization relates to the GitHub handle it
    carries: the decision stamped when the two were matched, else the same
    rule applied to what the entity holds now."""
    handle = _entity_github_org_handle(entity)
    ror_id = _entity_ror_id(entity)
    if handle is None or ror_id is None:
        return None
    stamp = entity.get(GITHUB_ROR_RELATION_KEY)
    if (
        isinstance(stamp, dict)
        and stamp.get("handle") == handle.casefold()
        and stamp.get("ror") == ror_id
        and stamp.get("relation") in {SAME, UNIT, UNRELATED}
    ):
        return Relation(
            kind=stamp["relation"], reason=str(stamp.get("reason") or "decided when matched"),
        )
    display = _github_display_name(entity)
    names = _ror_names_of_entity(entity, exclude=[handle, display])
    return classify_github_organization(
        handle=handle,
        ror=names,
        display_name=display,
        description=entity.get("_description"),
        website=entity.get("_blog"),
        location=entity.get("_location"),
    )


def _link_unit(
    child: dict[str, Any], parent: dict[str, Any], warnings: list[str], *, reason: str,
) -> None:
    """`child org:unitOf parent` and the inverse, unless the child already has
    a parent (then the record is an ancestor, not the direct parent)."""
    child_id, parent_id = child.get("id"), parent.get("id")
    if not isinstance(child_id, str) or not isinstance(parent_id, str):
        return
    if _set_unit_of(child, parent_id):
        warnings.append(f"Inferred org:unitOf on {child_id} → {parent_id} ({reason}).")
    if parent_id in {_ref_id(value) for value in _as_list(child.get(UNIT_OF_KEY))} and (
        _add_to_has_unit(parent, child_id)
    ):
        warnings.append(f"Inferred org:hasUnit on {parent_id} → {child_id}.")


def _fold_github_organizations(
    root: dict[str, Any] | None,
    related: list[Any],
    folds: list[tuple[dict[str, Any], dict[str, Any], Relation]],
    warnings: list[str],
) -> tuple[dict[str, Any] | None, list[Any]]:
    """Merge each GitHub-only organization into the ROR organization it is.

    ``folds`` holds ``(github org, ROR org, relation)``. The ROR organization
    keeps its id, name and type and takes the GitHub handle (its GitHub
    profile), the GitHub profile fields, repositories and hierarchy links;
    every reference to the GitHub organization (memberships, owners, units)
    then points at the ROR organization. A ROR organization that already
    holds another GitHub handle cannot be this one: the GitHub organization
    becomes its unit instead.
    """
    remap: dict[str, str] = {}
    folded: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for github_org, ror_org, relation in folds:
        github_id, ror_id = github_org.get("id"), ror_org.get("id")
        handle = _entity_github_org_handle(github_org)
        if not isinstance(github_id, str) or not isinstance(ror_id, str) or handle is None:
            continue
        carried = _entity_github_org_handle(ror_org)
        if _entity_ror_id(github_org) not in (None, ror_id) or carried not in (None, handle):
            # Two registry identities, or two GitHub accounts: not one organization.
            _link_unit(
                github_org, ror_org, warnings,
                reason=f"{ror_id} already holds another identity than '{handle}'",
            )
            continue
        _merge_identity_payload(
            ror_org,
            {key: value for key, value in github_org.items() if key not in _NOT_MERGED},
        )
        for key in (UNIT_OF_KEY, HAS_UNIT_KEY):
            ror_org[key] = [
                value for value in _as_list(ror_org.get(key))
                if _ref_id(value) not in {github_id, ror_id}
            ]
        ror_org[GITHUB_ROR_RELATION_KEY] = _relation_stamp(handle, ror_id, relation)
        remap[github_id] = ror_id
        folded.append((github_org, ror_org))
        warnings.append(
            f"GitHub organization {github_id} is ROR organization {ror_id} "
            f"({ror_org.get('schema:name')}) itself ({relation.reason}); merged it "
            "into the ROR organization, which keeps the handle as its GitHub profile.",
        )
    if not remap:
        return root, related

    for github_org, ror_org in folded:
        if root is github_org:
            root = ror_org
    folded_entities = [github_org for github_org, _ in folded]
    related = [
        entity for entity in related
        if entity is not root and not any(entity is gone for gone in folded_entities)
    ]
    return _repoint_references(root, related, remap)


def _repoint_references(
    root: dict[str, Any] | None, related: list[Any], remap: dict[str, str],
) -> tuple[dict[str, Any] | None, list[Any]]:
    """Point every reference to a merged-away id at its replacement, the way
    identity reconciliation does: memberships and contributions named after
    the old id are renamed, then references follow."""
    entities = [entity for entity in [root, *related] if isinstance(entity, dict)]
    _rewrite_composite_identities(
        [entity for entity in entities if entity.get("type") in _EDGE_TYPES], remap,
    )
    if isinstance(root, dict):
        root = _rewrite_identity_references(root, remap)
    related = [
        _rewrite_identity_references(entity, remap) if isinstance(entity, dict) else entity
        for entity in related
    ]
    for entity in [root, *related]:
        if isinstance(entity, dict) and entity.get("type") == ORGANIZATION_TYPE:
            for key in (UNIT_OF_KEY, HAS_UNIT_KEY, OWNS_KEY):
                if isinstance(entity.get(key), list):
                    entity[key] = _dedupe_refs(entity[key], drop=entity.get("id"))
    return root, related


_EDGE_TYPES = frozenset({"org:Membership", "pulse:Contribution"})
#: What a merged-away GitHub organization does not pass on: its identity
#: (the ROR organization keeps its own), its earlier decision about another
#: record, and the marker of a synthesized stub.
_NOT_MERGED = frozenset({"id", "idSource", GITHUB_ROR_RELATION_KEY, ROR_MATCH_KEY, "_stub"})


def _dedupe_refs(values: list[Any], *, drop: Any = None) -> list[Any]:
    seen: set[str] = set()
    out: list[Any] = []
    for value in values:
        ref = _ref_id(value)
        if ref is None or ref == drop or ref in seen:
            continue
        seen.add(ref)
        out.append(value)
    return out


def infer_org_units(
    assembled: AssembledOutput,
) -> tuple[AssembledOutput, list[str]]:
    """Stamp `org:unitOf` / `org:hasUnit` between a github-only org and a
    ROR-backed parent when name evidence makes the relationship clear.

    Triggers only when:

    - There is exactly **one** ROR-backed organization in the graph (the
      candidate parent).
    - There is at least one organization with a github handle but **no**
      ROR (the candidate child).
    - The github handle (split on `-`/`_`) shares at least one ≥2-char
      alphabetic token with any token in the ROR org's `schema:name`.

    Conservative on purpose: a single ROR + a name-token overlap is strong
    enough to avoid coincidence (e.g. `EPFL-Open-Science` shares `epfl`
    with the ROR org `EPFL — École Polytechnique Fédérale de Lausanne`),
    but bails out cleanly when multiple ROR orgs exist or no overlap is
    found. Only fills gaps; never overwrites an existing `org:unitOf`.
    """
    candidates: list[dict[str, Any]] = []
    if isinstance(assembled.root_entity, dict):
        candidates.append(assembled.root_entity)
    candidates.extend(
        entity for entity in assembled.related_entities if isinstance(entity, dict)
    )

    new_root: dict[str, Any] | None = (
        deepcopy(assembled.root_entity)
        if isinstance(assembled.root_entity, dict)
        else None
    )
    new_related: list[Any] = [
        deepcopy(entity) if isinstance(entity, dict) else entity
        for entity in assembled.related_entities
    ]
    new_candidates: list[dict[str, Any]] = []
    if new_root is not None:
        new_candidates.append(new_root)
    new_candidates.extend(e for e in new_related if isinstance(e, dict))

    organizations = [
        entity for entity in new_candidates if entity.get("type") == ORGANIZATION_TYPE
    ]
    ror_orgs = [org for org in organizations if _entity_ror_id(org) is not None]
    github_only_orgs = [
        org
        for org in organizations
        if _entity_ror_id(org) is None and _entity_github_org_handle(org) is not None
    ]

    warnings: list[str] = []

    if len(ror_orgs) != 1 or not github_only_orgs:
        return (
            AssembledOutput(
                root_entity=new_root if new_root is not None else assembled.root_entity,
                related_entities=new_related,
                excluded_entities=list(assembled.excluded_entities),
                warnings=list(assembled.warnings),
            ),
            warnings,
        )

    parent = ror_orgs[0]
    parent_id = parent.get("id")
    if not isinstance(parent_id, str) or not parent_id:
        return (
            AssembledOutput(
                root_entity=new_root if new_root is not None else assembled.root_entity,
                related_entities=new_related,
                excluded_entities=list(assembled.excluded_entities),
                warnings=list(assembled.warnings),
            ),
            warnings,
        )

    parent_name_tokens = _name_aliases(parent.get("schema:name"))
    folds: list[tuple[dict[str, Any], dict[str, Any], Relation]] = []

    for child in github_only_orgs:
        child_id = child.get("id")
        handle = _entity_github_org_handle(child)
        if not isinstance(child_id, str) or not child_id or handle is None:
            continue
        handle_tokens = _handle_aliases(handle) | _name_aliases(child.get("schema:name"))
        overlap = handle_tokens & parent_name_tokens
        if not overlap:
            continue
        # A GitHub organization named like the ROR organization is that
        # organization, not a unit of it.
        relation = _classify_github_entity(
            child, _ror_names_of_entity(parent, exclude=[]),
        )
        if relation.kind == SAME:
            folds.append((child, parent, relation))
            continue

        if _set_unit_of(child, parent_id):
            warnings.append(
                f"Inferred org:unitOf on {child_id} → {parent_id} "
                f"(matched on token{'s' if len(overlap) > 1 else ''} "
                f"{sorted(overlap)!r}).",
            )
        if _add_to_has_unit(parent, child_id):
            warnings.append(
                f"Inferred org:hasUnit on {parent_id} → {child_id}.",
            )

    if folds:
        new_root, new_related = _fold_github_organizations(
            new_root, new_related, folds, warnings,
        )

    return (
        AssembledOutput(
            root_entity=new_root if new_root is not None else assembled.root_entity,
            related_entities=new_related,
            excluded_entities=list(assembled.excluded_entities),
            warnings=list(assembled.warnings),
        ),
        warnings,
    )


# Tokens we drop when extracting query terms from a github handle. These are
# generic enough that searching for them on ROR gives mostly noise.
_GITHUB_HANDLE_GENERIC_TOKENS: frozenset[str] = frozenset(
    {
        "lab",
        "labs",
        "team",
        "group",
        "org",
        "project",
        "projects",
        "research",
        "code",
        "open",
        "source",
        "data",
        "science",  # too generic on its own; "data science" or "swiss data science" is fine
        "center",
        "centre",
        "institute",
        "institut",
        "the",
        "an",
        "and",
        "of",
        "for",
        "in",
        "at",
    },
)


def _github_handle_query_terms(handle: str, name: str | None) -> list[str]:
    """Build candidate ROR query strings from a github handle + display name.

    Strategy:
    1. Use the display name as-is when it's longer than the handle (more useful for ROR).
    2. Use the full handle (e.g. `SwissDataScienceCenter`) as a single query.
    3. Tokenize the handle on `-`/`_`, drop generic + short tokens.
    4. Return the most distinctive 2-3 tokens.

    Cap is intentional — each query becomes a ROR API call, so we trade recall
    for cost.
    """

    queries: list[str] = []

    name = (name or "").strip()
    handle = handle.strip()
    if name and name.lower() != handle.lower() and len(name) >= 3:
        queries.append(name)

    if handle and handle not in queries:
        queries.append(handle)

    # Tokenize handle on -/_, keep the meaningful parts.
    tokens = [
        part.lower()
        for part in re.split(r"[-_]+", handle)
        if len(part) >= 3 and part.lower() not in _GITHUB_HANDLE_GENERIC_TOKENS
    ]
    # Add the longest tokens first (most distinctive).
    tokens.sort(key=lambda token: -len(token))
    for token in tokens[:2]:
        if token not in {q.lower() for q in queries}:
            queries.append(token)

    return queries


def _ror_record_score(
    *,
    handle: str,
    name: str | None,
    ror_record: dict[str, Any],
) -> int:
    """Heuristic match score between a github org and a ROR record.

    Counts overlap between the github org's tokens (handle + display name)
    and the ROR org's name + aliases + acronyms. Higher = better.
    """

    gh_tokens = set(_handle_aliases(handle))
    if isinstance(name, str):
        gh_tokens.update(_name_aliases(name))
    if not gh_tokens:
        return 0

    ror_tokens: set[str] = set()
    ror_tokens.update(_name_aliases(ror_record.get("name")))
    aliases = ror_record.get("aliases")
    if isinstance(aliases, list):
        for alias in aliases:
            ror_tokens.update(_name_aliases(alias))
    acronyms = ror_record.get("acronyms")
    if isinstance(acronyms, list):
        for acronym in acronyms:
            if isinstance(acronym, str):
                ror_tokens.add(acronym.lower())

    return len(gh_tokens & ror_tokens)


def _despace(value: str) -> str:
    """Lowercase and strip all non-alphanumerics — turns 'Broad Institute' and
    'broad-institute' both into 'broadinstitute' for substring comparison."""
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _ror_match_has_nexus(
    *, handle: str, name: str | None, ror_record: dict[str, Any],
) -> bool:
    """Require a complete distinctive name, alias, or explicit acronym."""
    return organization_name_matches(ror_record, handle, name)


# Domain labels support metadata hints and diagnostic messages. Acceptance in
# _select_ror_parent uses organization_website_matches, which compares full
# hosts (including suffixes) and permits institutional subdomains.

# Common two-label public suffixes, so the registrable label is the org name
# (opig.stats.ox.ac.uk -> "ox") and not the suffix ("ac").
_TWO_PART_SUFFIXES = frozenset(
    """
    co.uk ac.uk org.uk gov.uk me.uk net.uk sch.uk plc.uk ltd.uk
    co.jp ac.jp or.jp ne.jp go.jp com.au org.au edu.au gov.au net.au asn.au
    co.nz ac.nz org.nz govt.nz net.nz com.br org.br edu.br gov.br net.br
    co.in ac.in org.in gov.in edu.in net.in com.cn edu.cn gov.cn org.cn net.cn
    co.za ac.za org.za gov.za com.mx org.mx edu.mx gob.mx com.sg edu.sg gov.sg org.sg
    com.hk edu.hk gov.hk org.hk co.kr or.kr ac.kr go.kr com.tw edu.tw gov.tw org.tw
    co.il ac.il org.il gov.il
    """.split(),
)

# Hosts that are not institutional domains — they carry no org-identity signal.
_GENERIC_HOSTS = frozenset(
    {
        "github", "gitlab", "bitbucket", "readthedocs", "wikipedia", "sites",
        "wordpress", "blogspot", "medium", "notion", "gitbook", "netlify",
        "vercel", "herokuapp", "pages",
    },
)


def _registrable_label(host: str) -> str | None:
    """Registrable name label of a host (the label left of the public suffix)."""
    host = host.strip().lower().rstrip(".")
    labels = [part for part in host.split(".") if part]
    if len(labels) < 2:
        return None
    if len(labels) >= 3 and ".".join(labels[-2:]) in _TWO_PART_SUFFIXES:
        return labels[-3]
    return labels[-2]


def _registrable_label_from_url(url: Any) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    netloc = urlparse(url if "//" in url else f"//{url}").netloc.lower()
    netloc = netloc.split("@")[-1].split(":")[0]  # strip any auth / port
    return _registrable_label(netloc)


def _org_domain_label(org_context: dict[str, Any] | None) -> str | None:
    """The org's own web-domain registrable label, or None when absent/generic."""
    if not org_context:
        return None
    label = _registrable_label_from_url(org_context.get("homepage", ""))
    return label if label and label not in _GENERIC_HOSTS else None


def _ror_domain_labels(record: dict[str, Any]) -> set[str]:
    """Registrable labels of a ROR record's website link(s), generic hosts dropped."""
    labels: set[str] = set()
    for url in record.get("links") or []:
        label = _registrable_label_from_url(url)
        if label and label not in _GENERIC_HOSTS:
            labels.add(label)
    return labels


# --- A2 external-id + A3 exact-name evidence --------------------------------
_PAREN_RE = re.compile(r"\([^)]*\)")


def _ror_external_ids(record: dict[str, Any]) -> set[str]:
    """`{type}:{value}` keys for a ROR record's external ids (grid/isni/…)."""
    ext = record.get("external_ids")
    if not isinstance(ext, dict):
        return set()
    return {
        f"{k.lower()}:{v.strip().lower()}"
        for k, v in ext.items()
        if isinstance(k, str) and isinstance(v, str) and v.strip()
    }


def _name_key(value: Any) -> str | None:
    """Despaced, country-qualifier-stripped, lowercased key for exact matching:
    'Hugging Face' / 'huggingface' -> 'huggingface'. >=4 chars to avoid trivia."""
    if not isinstance(value, str) or not value.strip():
        return None
    key = _despace(_PAREN_RE.sub("", value))
    return key if len(key) >= 4 else None


def _name_keys(*values: Any) -> set[str]:
    return {k for k in (_name_key(v) for v in values) if k}


def _ror_name_keys(record: dict[str, Any]) -> set[str]:
    keys = _name_keys(record.get("name"))
    for alias in record.get("aliases") or []:
        keys |= _name_keys(alias)
    return keys


def _ror_acronyms(record: dict[str, Any]) -> set[str]:
    return {
        a.lower() for a in (record.get("acronyms") or []) if isinstance(a, str) and a.strip()
    }


def _acronym_backed(
    record: dict[str, Any], org_context: dict[str, Any] | None, homepage: Any,
) -> bool:
    """Whether more than a shared acronym ties a GitHub org to a ROR record.

    "LINE" is a Japanese company on GitHub and a French laboratory in ROR: the
    acronym needs the website, a description naming the record, or a location
    in its country, as `classify_github_organization` requires."""
    context = org_context or {}
    website = organization_website_matches(homepage, record)
    return acronym_supported(
        ror_names_from_record(record),
        website_kind={True: "shared", False: "conflict"}.get(website),
        description=context.get("description"),
        location=context.get("location"),
    )


def _has_country_qualifier(name: Any) -> bool:
    """A trailing `(...)` — ROR's per-country record suffix, e.g. 'Google (Canada)'."""
    return isinstance(name, str) and bool(re.search(r"\([^)]*\)\s*$", name))


def _disambiguate_domain_matches(
    matches: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Pick the right ROR record among shortlist candidates that all share the
    org's web domain, or None to abstain.

    A shared institutional/parent domain spans many records: NIH (`nih.gov` ->
    NLM / NHLBI / NCI), a university campus (`nyu.edu`), or a multinational's
    per-country records (`google.com` -> 'Google (Canada)' / '(United States)').
    The bare first-match would pick an arbitrary sub-entity/region (the residual
    'parent-domain collision'). Instead:

      * 1 match           -> accept it.
      * N regional variants of ONE org (same country-stripped name) -> accept the
        single unqualified 'global' record if present; else abstain.
      * N distinct sub-entities (different names) -> abstain (the domain is an
        umbrella; let name-token matching / the selector decide).
    """
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]
    base_names = {_despace(_PAREN_RE.sub("", str(m.get("name") or ""))) for m in matches}
    if len(base_names) == 1:
        unqualified = [m for m in matches if not _has_country_qualifier(m.get("name"))]
        if len(unqualified) == 1:
            return unqualified[0]
    return None


def _stamp_match(
    hit: dict[str, Any], tier: str, confidence: float, handle: str, warnings: list[str],
) -> dict[str, Any]:
    """Record which cascade tier accepted a ROR match (provenance), then return
    it. The `_*` fields are internal — stripped from output by default."""
    hit["_ror_match_tier"] = tier
    hit["_ror_match_confidence"] = confidence
    warnings.append(
        f"github_handle_parents: selected ROR '{hit.get('id')}' for handle "
        f"'{handle}' via {tier} (confidence={confidence:.2f}).",
    )
    return hit


def _build_minimal_ror_org(ror_record: dict[str, Any]) -> dict[str, Any] | None:
    """Construct a minimal `org:Organization` entity from a ROR search hit.

    Returns None if the record lacks an id or name (can't be a useful org).
    """

    ror_id = ror_record.get("id")
    name = ror_record.get("name")
    if not isinstance(ror_id, str) or not ror_id or not isinstance(name, str) or not name:
        return None
    return {
        "id": ror_id,
        "type": "org:Organization",
        "shacl": "pulse:OrganizationShape",
        "identifiers": {
            "pulse:ror": ror_id,
            "pulse:infoscienceOrganizationIdentifier": None,
            "pulse:githubOrganizationHandle": None,
            "uuid": str(uuid4()),
        },
        "idSource": "pulse:ror",
        "schema:name": name,
        # The v2.1.2 OrganizationShape requires at least one of
        # schema:identifier, pulse:githubOrganizationHandle, or
        # pulse:infoscienceOrganizationIdentifier. Surface the ROR id as
        # schema:identifier so the stub satisfies the constraint without
        # needing additional enrichment.
        "schema:identifier": ror_id,
        "pulse:ror": ror_id,
        "pulse:githubOrganizationHandle": None,
        "pulse:infoscienceOrganizationIdentifier": None,
        "pulse:OrganizationType": load_policy(
            "policies.extraction",
        ).classify_organization(ror_record.get("types")),
        "pulse:githubOrgFollowers": None,
        "org:hasUnit": [],
        "org:unitOf": [],
        "pulse:owns": [],
    }


# Deterministic fallback bar (rule_based runtime, no LLM selector): accept a
# ROR parent only when the single best candidate shares at least this many
# tokens with the github org. A single shared token is almost always a
# coincidental collision (`imaging-plaza` ↔ "Plaza Community Services").
_RULE_BASED_ROR_MIN_SCORE = 2


def _org_context_for_selector(org: dict[str, Any]) -> dict[str, Any] | None:
    """Disambiguation context for the ROR selector, drawn from the github org
    entity's own metadata.

    The GitHub `description` is the strongest signal — "Center for Digital
    Trust — Link between EPFL/IC labs and industry" names the parent
    outright. These internal `_*` fields are stamped by the org agent from
    the GitHub profile and stripped before JSON-LD output, but they are
    present in the graph at this stage.
    """
    context: dict[str, Any] = {}
    for src_key, ctx_key in (
        ("_description", "description"),
        ("_location", "location"),
        ("_blog", "homepage"),
        ("_company", "company"),
        ("_profile_readme", "profile_readme"),
    ):
        value = org.get(src_key)
        if isinstance(value, str) and value.strip():
            context[ctx_key] = value.strip()
    # External ids the org already carries (rare for github-only orgs; present
    # for ORCID-sourced / bio-mined affiliations) — `{type}:{value}` keys for
    # the A2 external-id match against a ROR candidate's external_ids.
    identifiers = org.get("identifiers")
    if isinstance(identifiers, dict):
        ext: set[str] = set()
        for key, value in identifiers.items():
            if not isinstance(key, str) or not isinstance(value, str) or not value.strip():
                continue
            for kind in ("wikidata", "grid", "isni", "fundref"):
                if kind in key.lower():
                    ext.add(f"{kind}:{value.strip().lower()}")
        if ext:
            context["external_ids"] = sorted(ext)
    return context or None


# Acronym-shaped tokens (EPFL, CERN, ETHZ) — 3-6 uppercase letters.
_ACRONYM_RE = re.compile(r"\b[A-Z]{3,6}\b")
# Domain labels that carry no institutional signal.
_GENERIC_DOMAIN_LABELS: frozenset[str] = frozenset(
    {"www", "com", "org", "net", "edu", "io", "github", "gitlab", "dev",
     "app", "page", "pages", "site", "web"},
)


def _extra_ror_queries_from_metadata(org: dict[str, Any]) -> list[str]:
    """Mine the org's description + homepage for institution hints that widen
    the ROR search.

    The parent is frequently named in the bio even when the handle gives
    nothing — c4dt's description "Link between EPFL/IC labs and industry"
    and homepage `c4dt.epfl.ch` both point straight at EPFL, which a handle-
    only search ("c4dt", "Center for Digital Trust") never surfaces.
    """
    queries: list[str] = []

    def _add(term: str) -> None:
        if term and term not in queries:
            queries.append(term)

    description = org.get("_description")
    if isinstance(description, str):
        for match in _ACRONYM_RE.finditer(description):
            _add(match.group(0))
    for url_key in ("_blog", "_html_url"):
        url = org.get(url_key)
        if not isinstance(url, str) or not url.strip():
            continue
        netloc = urlparse(url if "//" in url else f"//{url}").netloc.lower()
        for label in netloc.split("."):
            if 3 <= len(label) <= 12 and label not in _GENERIC_DOMAIN_LABELS:
                _add(label)
    return queries


def _ror_candidate_shortlist(
    *,
    handle: str,
    org_name: str | None,
    ror_provider: Any,
    queries: list[str],
    max_candidates: int,
    warnings: list[str],
) -> list[tuple[int, dict[str, Any]]]:
    """Search ROR for `queries` and return a deduped, recall-friendly shortlist
    of `(token_overlap_score, ror_record)` tuples for the selector to choose
    from.

    The real parent (an umbrella institution like EPFL) often shares only a
    single token with a lab handle, so the shortlist keeps both the
    token-overlap-strongest hits AND the ROR-relevance-#1 hit of each query
    (ROR's own ranking surfaces `EPFL` as the top hit for the query `epfl`).
    The selector — not a token threshold — does the precision filtering.
    """
    # ror_id -> (token_score, best_ror_rank, hit)
    found: dict[str, tuple[int, int, dict[str, Any]]] = {}
    for query in queries:
        try:
            hits = ror_provider.search_organizations(query)
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                f"github_handle_parents: ROR search failed for query "
                f"'{query}' (handle '{handle}'): {exc}",
            )
            continue
        if not isinstance(hits, list):
            continue
        for rank, hit in enumerate(hits):
            if not isinstance(hit, dict):
                continue
            ror_id = hit.get("id")
            if not isinstance(ror_id, str) or not ror_id:
                continue
            score = _ror_record_score(handle=handle, name=org_name, ror_record=hit)
            existing = found.get(ror_id)
            if (
                existing is None
                or score > existing[0]
                or (score == existing[0] and rank < existing[1])
            ):
                found[ror_id] = (score, rank, hit)

    if not found:
        return []

    # Each query's ROR-#1 hit (rank 0) first — that is where an umbrella
    # institution surfaces even on a single shared token — then the rest by
    # descending token score, ROR rank as the tie-break.
    relevance_top = [ror_id for ror_id, (_, rank, _) in found.items() if rank == 0]
    by_score = sorted(found.items(), key=lambda item: (-item[1][0], item[1][1]))

    ordered_ids: list[str] = []
    for ror_id in relevance_top:
        if ror_id not in ordered_ids:
            ordered_ids.append(ror_id)
    for ror_id, _ in by_score:
        if ror_id not in ordered_ids:
            ordered_ids.append(ror_id)

    return [
        (found[ror_id][0], found[ror_id][2]) for ror_id in ordered_ids[:max_candidates]
    ]


# Tier C — LLM parent selector. Mode gates whether its pick is applied:
#   apply  (default) — the agent decides (current behaviour).
#   shadow           — the agent runs and its pick is LOGGED against the
#                      deterministic outcome, but the deterministic pick is
#                      used. Lets operators measure agreement on the hard
#                      region/sub-entity tail before trusting the agent.
#   off              — the agent never runs; deterministic only.
_AGENT_MODE_ENV = "V2_ROR_PARENT_AGENT_MODE"


def _ror_agent_mode() -> str:
    raw = (os.getenv(_AGENT_MODE_ENV) or "apply").strip().lower()
    return raw if raw in {"apply", "shadow", "off"} else "apply"


def _rule_based_pick(
    shortlist: list[tuple[int, dict[str, Any]]],
) -> tuple[dict[str, Any] | None, int]:
    """Deterministic Tier-B pick: the single unambiguous token-overlap winner
    (score >= floor AND strictly beats the runner-up), or (None, best_score)."""
    if not shortlist:
        return None, -1
    ranked = sorted(shortlist, key=lambda item: -item[0])
    best_score, best_hit = ranked[0]
    second_score = ranked[1][0] if len(ranked) > 1 else -1
    if best_score >= _RULE_BASED_ROR_MIN_SCORE and best_score > second_score:
        return best_hit, best_score
    return None, best_score


async def _run_parent_agent(
    *,
    parent_selector: Any,
    handle: str,
    org_name: str | None,
    org_context: dict[str, Any] | None,
    shortlist: list[tuple[int, dict[str, Any]]],
    warnings: list[str],
    log_decline: bool,
) -> tuple[str | None, dict[str, Any] | None, float, str]:
    """Run the LLM parent selector over the shortlist. Returns
    (ror_id, hit, confidence, reason) or (None, None, 0.0, reason).
    ``log_decline`` appends decline/failure warnings only in apply mode."""
    from git_metadata_extractor.agents.llm.refiners.ror_parent.agent import (  # noqa: PLC0415
        RorCandidate,
        RorParentSelectorInput,
    )

    by_ror_id: dict[str, dict[str, Any]] = {}
    candidates: list[RorCandidate] = []
    for score, hit in shortlist:
        ror_id = hit.get("id")
        if not isinstance(ror_id, str) or not ror_id:
            continue
        by_ror_id[ror_id] = hit
        country = hit.get("country")
        candidates.append(
            RorCandidate(
                ror_id=ror_id,
                name=hit.get("name") if isinstance(hit.get("name"), str) else ror_id,
                aliases=[a for a in (hit.get("aliases") or []) if isinstance(a, str)],
                acronyms=[a for a in (hit.get("acronyms") or []) if isinstance(a, str)],
                types=[t for t in (hit.get("types") or []) if isinstance(t, str)],
                country=(country.get("country_name") if isinstance(country, dict) else None),
                token_overlap_score=score,
            ),
        )
    if not candidates:
        return None, None, 0.0, "no candidates"
    try:
        patch = await parent_selector.run(
            refiner_input=RorParentSelectorInput(
                github_handle=handle,
                github_org_name=org_name,
                org_context=org_context,
                candidates=candidates,
            ),
        )
    except Exception as exc:  # noqa: BLE001
        if log_decline:
            warnings.append(
                f"github_handle_parents: ROR parent selector failed for handle "
                f"'{handle}': {exc}. Leaving the org standalone.",
            )
        return None, None, 0.0, f"error: {exc}"
    chosen_ror_id = patch.accepted_ror_id()
    if chosen_ror_id is None:
        if log_decline:
            warnings.append(
                f"github_handle_parents: ROR parent selector declined for handle "
                f"'{handle}' ({len(candidates)} candidate(s)); no parent stamped.",
            )
        return None, None, float(patch.confidence), patch.reason
    return chosen_ror_id, by_ror_id.get(chosen_ror_id), float(patch.confidence), patch.reason


async def _select_ror_parent(
    *,
    handle: str,
    org_name: str | None,
    shortlist: list[tuple[int, dict[str, Any]]],
    parent_selector: Any,
    org_context: dict[str, Any] | None,
    warnings: list[str],
) -> dict[str, Any] | None:
    """Choose the one ROR record that is the github org's parent, or None.

    With an LLM `parent_selector`, the model picks (or declines) using the
    geography / coincidental-collision rules in its system prompt. Without
    one (rule_based runtime), fall back to a strict deterministic rule:
    accept the single best token-overlap match only when it is an unambiguous
    winner scoring at least `_RULE_BASED_ROR_MIN_SCORE`.
    """
    if not shortlist:
        return None

    org_label = _org_domain_label(org_context)
    homepage = (org_context or {}).get("homepage")
    org_ext = set((org_context or {}).get("external_ids") or [])
    org_name_keys = _name_keys(org_name, handle)

    # TIER A — deterministic, decisive accepts in descending precision. Each
    # scans the whole shortlist so a higher tier always wins over a lower one.
    #   A1 web-domain   (broadinstitute.org == www.broadinstitute.org)
    #   A2 external id  (shared grid/isni/wikidata/fundref)
    #   A3 exact name (normalised equality), or acronym with a second signal
    if org_label:
        domain_matches = [
            hit for _score, hit in shortlist
            if organization_website_matches(homepage, hit) is True
        ]
        chosen = _disambiguate_domain_matches(domain_matches)
        if chosen is not None:
            return _stamp_match(chosen, "A1_domain", 0.98, handle, warnings)
        if len(domain_matches) > 1:
            warnings.append(
                f"github_handle_parents: A1 web-domain ambiguous for handle "
                f"'{handle}' ('{org_label}' shared by {len(domain_matches)} records: "
                f"{[m.get('name') for m in domain_matches][:4]}) — deferring to "
                f"name/selector.",
            )
    if org_ext:
        for _score, hit in shortlist:
            if org_ext & _ror_external_ids(hit):
                return _stamp_match(hit, "A2_external_id", 0.99, handle, warnings)
    if org_name_keys:
        for _score, hit in shortlist:
            if organization_website_matches(homepage, hit) is False:
                continue
            if org_name_keys & _ror_name_keys(hit):
                return _stamp_match(hit, "A3_exact_name", 0.95, handle, warnings)
            if org_name_keys & _ror_acronyms(hit) and _acronym_backed(hit, org_context, homepage):
                return _stamp_match(hit, "A3_exact_acronym", 0.9, handle, warnings)

    # --- candidate selection: rule-based unambiguous winner, or the LLM picker ---
    mode = _ror_agent_mode()
    agent_available = parent_selector is not None

    chosen_hit: dict[str, Any] | None
    if agent_available and mode == "apply":
        # Tier C decides (current behaviour).
        chosen_ror_id, chosen_hit, conf, reason = await _run_parent_agent(
            parent_selector=parent_selector, handle=handle, org_name=org_name,
            org_context=org_context, shortlist=shortlist, warnings=warnings,
            log_decline=True,
        )
        if chosen_hit is None:
            return None
        provenance = f"LLM selector (confidence={conf:.2f}): {reason}"
        match_tier, match_conf = "B_llm", conf
    else:
        det_hit, det_score = _rule_based_pick(shortlist)
        if agent_available and mode == "shadow":
            # Run Tier C for observability only; the deterministic pick is used.
            a_id, _a_hit, a_conf, _a_reason = await _run_parent_agent(
                parent_selector=parent_selector, handle=handle, org_name=org_name,
                org_context=org_context, shortlist=shortlist, warnings=warnings,
                log_decline=False,
            )
            det_id = det_hit.get("id") if det_hit else None
            warnings.append(
                f"github_handle_parents: [agent-shadow] handle '{handle}': agent "
                f"would pick '{a_id}' (conf={a_conf:.2f}); deterministic picks "
                f"'{det_id}'; agree={a_id == det_id}.",
            )
        if det_hit is None:
            return None
        chosen_hit = det_hit
        chosen_ror_id = det_hit.get("id")
        provenance = f"token-overlap winner (score={det_score})"
        match_tier, match_conf = "B_rule", 0.70

    if chosen_hit is None:
        return None

    # TIER B — distinctive-token nexus guard (applies to both selection paths):
    # reject a pick that shares no distinctive token/acronym/substring with the
    # org (the generic-token coincidence: `foundry` -> Jøtul, `ai` -> Ai Corp).
    if not _ror_match_has_nexus(handle=handle, name=org_name, ror_record=chosen_hit):
        warnings.append(
            f"github_handle_parents: rejected ROR '{chosen_ror_id}' for handle "
            f"'{handle}' — no distinctive name nexus (coincidental match).",
        )
        return None

    if organization_website_matches(homepage, chosen_hit) is False:
        warnings.append(
            f"github_handle_parents: rejected ROR '{chosen_ror_id}' for handle "
            f"'{handle}': web-domain mismatch.",
        )
        return None

    chosen_hit["_ror_match_tier"] = match_tier
    chosen_hit["_ror_match_confidence"] = match_conf
    warnings.append(
        f"github_handle_parents: selected ROR '{chosen_ror_id}' for handle "
        f"'{handle}' — {provenance}.",
    )
    return chosen_hit


def _attach_ror_parent_candidates(
    organizations: list[dict[str, Any]],
    *,
    by_id: dict[str, dict[str, Any]],
    by_ror: dict[str, dict[str, Any]],
    inserted: dict[str, dict[str, Any]],
    warnings: list[str],
) -> list[dict[str, Any]]:
    """Make the ROR record the org agent found for a lab's GitHub organization
    its parent. Returns the organizations handled (no ROR search needed)."""
    handled: list[dict[str, Any]] = []
    for org in organizations:
        candidate = org.pop(ROR_PARENT_CANDIDATE_KEY, None)
        if not isinstance(candidate, dict) or _entity_ror_id(org) is not None:
            continue
        ror_id = candidate.get("id")
        org_id = org.get("id")
        if not isinstance(ror_id, str) or not ror_id or not isinstance(org_id, str) or not org_id:
            continue
        handled.append(org)
        parents = {_ref_id(value) for value in _as_list(org.get(UNIT_OF_KEY))} - {None}
        if parents and ror_id not in parents:
            # A nearer parent is known (an Infoscience unit); the record is
            # an ancestor, and adding it unlinked would leave an orphan.
            continue
        parent = by_ror.get(ror_id) or by_id.get(ror_id) or inserted.get(ror_id)
        if parent is None:
            parent = _build_minimal_ror_org(candidate)
            if parent is None:
                continue
            parent[ROR_MATCH_KEY] = deepcopy(candidate)
            inserted[ror_id] = parent
            by_id[ror_id] = parent
            by_ror[ror_id] = parent
            warnings.append(
                f"Inserted ROR organization '{ror_id}' ({candidate.get('name')}) as "
                f"parent of GitHub organization {org_id}.",
            )
        _link_unit(
            org, parent, warnings,
            reason=f"the GitHub organization is a unit of ROR record '{parent.get('schema:name')}'",
        )
    return handled


async def _the_organisation_not_its_branch(
    hit: dict[str, Any],
    *,
    providers: Any,
    query: str,
    homepage: Any,
    warnings: list[str],
) -> dict[str, Any]:
    """The organisation a national branch belongs to, when the GitHub account
    names the organisation: `microsoft` is Microsoft, not "Microsoft (Norway)",
    whichever branch the search listed first. The organisation agent's rule
    (`_lift_to_namesake_parent`): a website that is the branch's keeps it."""
    # The organisation agent imports pipeline stages; importing it here at
    # module level would close the loop.
    from git_metadata_extractor.agents.rule_based.organization_agent import (  # noqa: PLC0415
        _lift_to_namesake_parent,
    )

    if getattr(providers, "ror", None) is None:
        return hit
    lifted = await _lift_to_namesake_parent(
        hit, providers=providers, ror_query=query, country=None, warnings=warnings, homepage=homepage,
    )
    if lifted is hit:
        return hit
    return {**lifted, **{key: hit[key] for key in ("_ror_match_tier", "_ror_match_confidence") if key in hit}}


async def infer_github_handle_parents(
    assembled: AssembledOutput,
    *,
    providers: Any = None,
    parent_selector: Any = None,
    max_candidates_per_handle: int = 10,
) -> tuple[AssembledOutput, list[str]]:
    """For every github-only org in the graph, find its ROR parent
    organization — when there genuinely is one — and add it to the graph.

    The github org always remains a standalone entity (its `id` and other
    fields are untouched). Resolution:

    1. Builds query strings from the github org's handle and display name,
       plus institution hints mined from its description / homepage (the
       parent is often named there — c4dt's bio "Link between EPFL/IC labs"
       points at EPFL, which a handle-only search never surfaces).
    2. Calls `providers.ror.search_organizations(query)` for each (cached)
       and assembles a recall-friendly shortlist of candidate ROR records —
       both the token-overlap-strongest hits and the ROR-relevance-top hit
       of each query (the umbrella institution often shares only one token
       with a lab handle, e.g. `epfl-lasa` ↔ EPFL).
    3. Hands the shortlist to `parent_selector` — an LLM agent that picks the
       single ROR organization that is genuinely the parent (applying
       geography and coincidental-collision rules) or declines. Without a
       selector (rule_based runtime) a strict deterministic fallback accepts
       only an unambiguous, multi-token winner.
    4. Inserts ONLY the chosen ROR org — never unrelated "sibling" matches,
       which a fuzzy top-K used to scatter into the graph — and stamps
       `org:unitOf` / `org:hasUnit`. When the selector declines, the github
       org is left standalone: a wrong parent is worse than no parent.

    Two cases differ:

    - The org agent already matched the GitHub organization to a ROR record
      and found it to be a unit of it (`_ror_parent_candidate`, e.g.
      epfl-dlab → EPFL): that record becomes the parent without a search,
      provider or not.
    - The chosen record *is* the GitHub organization (its handle or display
      name is the record's name or acronym, e.g. SwissDataScienceCenter →
      Swiss Data Science Center). The GitHub organization is then merged
      into the ROR organization instead of becoming its unit.

    No-ops gracefully when `providers.ror` is None and no org carries a
    parent candidate. Never overwrites an existing `org:unitOf`, and reuses
    an already-in-graph ROR entity rather than duplicating.
    """

    ror_provider = getattr(providers, "ror", None) if providers is not None else None
    has_hints = any(
        isinstance(entity, dict) and isinstance(entity.get(ROR_PARENT_CANDIDATE_KEY), dict)
        for entity in [assembled.root_entity, *assembled.related_entities]
    )
    if ror_provider is None and not has_hints:
        return assembled, []

    new_root: dict[str, Any] | None = (
        deepcopy(assembled.root_entity)
        if isinstance(assembled.root_entity, dict)
        else None
    )
    new_related: list[Any] = [
        deepcopy(entity) if isinstance(entity, dict) else entity
        for entity in assembled.related_entities
    ]
    new_candidates: list[dict[str, Any]] = []
    if new_root is not None:
        new_candidates.append(new_root)
    new_candidates.extend(e for e in new_related if isinstance(e, dict))

    organizations = [
        entity for entity in new_candidates if entity.get("type") == ORGANIZATION_TYPE
    ]
    # Index existing orgs so we don't duplicate a ROR entity that's already
    # been brought into the graph (either by an upstream stage or by a
    # previous github org in this same loop).
    by_id: dict[str, dict[str, Any]] = {}
    by_ror: dict[str, dict[str, Any]] = {}
    for org in organizations:
        org_id = org.get("id")
        if isinstance(org_id, str) and org_id:
            by_id.setdefault(org_id, org)
        ror = _entity_ror_id(org)
        if isinstance(ror, str) and ror:
            by_ror.setdefault(ror, org)

    warnings: list[str] = []
    inserted: dict[str, dict[str, Any]] = {}
    folds: list[tuple[dict[str, Any], dict[str, Any], Relation]] = []
    hinted = _attach_ror_parent_candidates(
        organizations, by_id=by_id, by_ror=by_ror, inserted=inserted, warnings=warnings,
    )

    for org in organizations if ror_provider is not None else []:
        # Skip orgs that already have a ROR id (they're already canonical).
        if _entity_ror_id(org) is not None or any(org is done for done in hinted):
            continue
        handle = _entity_github_org_handle(org)
        if not handle:
            continue
        org_id = org.get("id") if isinstance(org.get("id"), str) else None
        if not org_id:
            continue
        org_name = org.get("schema:name") if isinstance(org.get("schema:name"), str) else None
        org_context = _org_context_for_selector(org)

        # Build query terms then search ROR. Cache hits make repeated runs cheap.
        # Mine the org's own description / homepage for institution hints —
        # the parent is often named there even when the handle gives nothing.
        queries = _github_handle_query_terms(handle, org_name)
        for extra_query in _extra_ror_queries_from_metadata(org):
            if extra_query not in queries:
                queries.append(extra_query)
        if not queries:
            continue
        # Blocking ROR HTTP: off the event loop, which serves other requests.
        shortlist = await asyncio.to_thread(
            _ror_candidate_shortlist,
            handle=handle,
            org_name=org_name,
            ror_provider=ror_provider,
            queries=queries,
            max_candidates=max_candidates_per_handle,
            warnings=warnings,
        )
        if not shortlist:
            continue

        chosen_hit = await _select_ror_parent(
            handle=handle,
            org_name=org_name,
            shortlist=shortlist,
            parent_selector=parent_selector,
            org_context=org_context,
            warnings=warnings,
        )
        if chosen_hit is None:
            continue
        chosen_hit = await _the_organisation_not_its_branch(
            chosen_hit,
            providers=providers,
            query=org_name or handle,
            homepage=(org_context or {}).get("homepage"),
            warnings=warnings,
        )
        chosen_ror_id = chosen_hit.get("id")
        if not isinstance(chosen_ror_id, str) or not chosen_ror_id:
            continue

        parent_entity = (
            by_ror.get(chosen_ror_id)
            or by_id.get(chosen_ror_id)
            or inserted.get(chosen_ror_id)
        )
        if parent_entity is None:
            parent_entity = _build_minimal_ror_org(chosen_hit)
            if parent_entity is None:
                continue
            parent_entity[ROR_MATCH_KEY] = ror_record_snapshot(chosen_hit)
            inserted[chosen_ror_id] = parent_entity
            by_id[chosen_ror_id] = parent_entity
            by_ror[chosen_ror_id] = parent_entity
        # Provenance: which cascade tier accepted this match + its confidence
        # (internal `_*` fields, stripped from output unless include_internal).
        if "_ror_match_tier" in chosen_hit:
            parent_entity["_ror_match_tier"] = chosen_hit["_ror_match_tier"]
            parent_entity["_ror_match_confidence"] = chosen_hit.get("_ror_match_confidence")
        relation = _classify_github_entity(org, ror_names_from_record(chosen_hit))
        if relation.kind == SAME:
            folds.append((org, parent_entity, relation))
            continue
        if "_ror_match_tier" in chosen_hit:
            warnings.append(
                f"Inserted ROR organization '{chosen_ror_id}' "
                f"({chosen_hit.get('name')}) as parent of github handle "
                f"'{handle}'.",
            )

        parent_id = parent_entity.get("id")
        if not isinstance(parent_id, str) or not parent_id:
            continue
        if _set_unit_of(org, parent_id):
            warnings.append(
                f"Inferred org:unitOf on {org_id} → {parent_id} "
                f"(github handle '{handle}' resolved to ROR record "
                f"'{parent_entity.get('schema:name')}').",
            )
        if _add_to_has_unit(parent_entity, org_id):
            warnings.append(f"Inferred org:hasUnit on {parent_id} → {org_id}.")

    # Append the newly-inserted ROR org entities to the related list.
    for ror_id, entity in inserted.items():
        new_related.append(entity)
    if folds:
        new_root, new_related = _fold_github_organizations(
            new_root, new_related, folds, warnings,
        )

    updated = AssembledOutput(
        root_entity=new_root if new_root is not None else assembled.root_entity,
        related_entities=new_related,
        excluded_entities=list(assembled.excluded_entities),
        warnings=list(assembled.warnings),
    )
    return updated, warnings


def _index_owners_and_orgs_by_handle(
    reconciled: ReconciledEntities,
) -> dict[str, dict[str, Any]]:
    """Build `lower-cased handle -> entity` for both Persons and Organizations
    sourced from the reconciled bucket dict (not from an `AssembledOutput`)."""

    index: dict[str, dict[str, Any]] = {}
    for bucket in ("persons", "organizations"):
        for entity in reconciled.entities.get(bucket, []) or []:
            if not isinstance(entity, dict):
                continue
            handle = _entity_owner_handle(entity)
            if handle:
                index.setdefault(handle, entity)
    return index


def guarantee_repo_author(
    reconciled: ReconciledEntities,
) -> tuple[ReconciledEntities, list[str]]:
    """Use an observed Person owner when repository author evidence is absent.

    An Organization or unknown account is not evidence for a Person author.
    Leave those authors empty; canonical SHACL reports its minCount constraint
    as a warning. Ownership also does not establish any contribution count.
    """
    repositories = reconciled.entities.get("repositories")
    if not isinstance(repositories, list) or not repositories:
        return reconciled, []
    owner_index = _index_owners_and_orgs_by_handle(reconciled)
    warnings: list[str] = []
    new_repos: list[dict[str, Any]] = []
    for entity in repositories:
        if not isinstance(entity, dict) or entity.get("schema:author"):
            new_repos.append(entity)
            continue
        cloned = deepcopy(entity)
        repo_id = entity.get("id", "<unknown>")
        owner_handle = _owner_handle_for_repo(entity)
        owner = owner_index.get(owner_handle) if owner_handle else None
        if isinstance(owner, dict) and owner.get("type") == "schema:Person" and owner.get("id"):
            cloned["schema:author"] = [owner["id"]]
            warnings.append(
                f"Empty repository author list: stamped fallback owner '{owner['id']}' "
                f"as schema:author on {repo_id}. No contribution count inferred.",
            )
        else:
            cloned["schema:author"] = []
            warnings.append(
                f"Repository {repo_id} has no supported Person author; "
                "left schema:author empty. Canonical SHACL requires an author "
                "and will report missing evidence.",
            )
        new_repos.append(cloned)
    new_entities = {bucket: list(value) for bucket, value in reconciled.entities.items()}
    new_entities["repositories"] = new_repos
    return reconciled.model_copy(update={"entities": new_entities}), warnings


def _strip_github_props(entity: dict[str, Any]) -> list[str]:
    """Remove GitHub-derived properties from `entity`. Returns the keys cleared."""
    cleared: list[str] = []
    for key in ("pulse:githubOrgFollowers", "pulse:githubOrganizationHandle"):
        if entity.get(key) not in (None, ""):
            entity[key] = None
            cleared.append(key)
    identifiers = entity.get("identifiers")
    if isinstance(identifiers, dict):
        if isinstance(identifiers.get("pulse:githubOrganizationHandle"), str):
            identifiers["pulse:githubOrganizationHandle"] = None
            cleared.append("identifiers.pulse:githubOrganizationHandle")
    return cleared


def _github_unit_for_handle(
    parent: dict[str, Any],
    *,
    handle: str,
    unit_iri: str,
    id_index: dict[str, dict[str, Any]],
    by_handle: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """The organization already in the graph that is the GitHub account
    `handle`: a unit of `parent` with that handle, the entity at the
    account's URL, or any organization without ROR carrying the handle."""
    for unit_ref in _as_list(parent.get(HAS_UNIT_KEY)):
        child = id_index.get(_ref_id(unit_ref) or "")
        if child is not None and _entity_github_org_handle(child) == handle:
            return child
    return id_index.get(unit_iri) or by_handle.get(handle)


def _move_github_repositories(
    parent: dict[str, Any],
    unit: dict[str, Any],
    *,
    handle: str,
    repositories: list[dict[str, Any]],
) -> list[str]:
    """Move the repositories `handle` owns on GitHub from `parent` to `unit`:
    `pulse:owns`, the internal owns list, and each repository's
    `pulse:ownedBy`. Returns the repository ids moved."""
    parent_id, unit_id = parent.get("id"), unit.get("id")
    moved: list[str] = []
    for key in (OWNS_KEY, INTERNAL_OWNS_KEY):
        values = parent.get(key)
        if not isinstance(values, list):
            continue
        keep: list[Any] = []
        take: list[Any] = []
        for value in values:
            owner = _extract_github_owner_from_url(value)
            (take if owner is not None and owner.lower() == handle else keep).append(value)
        if not take:
            continue
        parent[key] = keep
        unit[key] = _dedupe_refs([*_as_list(unit.get(key)), *take])
        moved.extend(ref for value in take if (ref := _ref_id(value)) and ref not in moved)
    for repository in repositories:
        owned_by = repository.get(OWNED_BY_KEY)
        if _ref_id(owned_by) != parent_id or _owner_handle_for_repo(repository) != handle:
            continue
        repository[OWNED_BY_KEY] = {"@id": unit_id} if isinstance(owned_by, dict) else unit_id
        repo_id = repository.get("id")
        if isinstance(repo_id, str) and repo_id not in moved:
            moved.append(repo_id)
    return moved


def demote_github_props_to_units(  # noqa: C901, PLR0912, PLR0915
    assembled: AssembledOutput,
) -> tuple[AssembledOutput, list[str]]:
    """Settle the GitHub handle a ROR-identified organization carries.

    A ROR organization reaches this stage with a `pulse:githubOrganizationHandle`
    when an upstream stage matched a GitHub organization to the ROR record and
    stamped both on one entity (the org agent, the LLM organization resolver,
    a merge on the shared handle). Whether that is right depends on what the
    GitHub organization is (`github_ror_identity`; the decision stamped when
    the two were matched, else the same rule applied to the names now):

    1. **The ROR organization itself** (github.com/SwissDataScienceCenter is
       the Swiss Data Science Center). Nothing moves: the handle becomes the
       organization's GitHub `pulse:OrganizationProfile` in the canonical
       projection, and the GitHub profile fields feed the raw profile. The
       follower count has no canonical property; it is kept for the raw
       profile's `pulse:followerCount` (`_followers_count`).
    2. **A unit of it, or unrelated** (github.com/epfl-dlab is a lab of EPFL;
       Imaging-Plaza/git-metadata-extractor issues #29/#33). The GitHub
       organization is its own `org:Organization`: an existing one with that
       handle, else a new one at `https://github.com/<handle>` named with its
       GitHub display name (the bare handle only when GitHub gave none). It
       takes the handle, follower count and GitHub profile fields, and the
       repositories it owns on GitHub (`pulse:owns`, and `pulse:ownedBy` on
       the repositories); it is `org:unitOf` the ROR organization. The ROR
       organization keeps its name, type, other repositories and memberships.
    """
    new_root: dict[str, Any] | None = (
        deepcopy(assembled.root_entity)
        if isinstance(assembled.root_entity, dict)
        else None
    )
    new_related: list[Any] = [
        deepcopy(entity) if isinstance(entity, dict) else entity
        for entity in assembled.related_entities
    ]
    candidates: list[dict[str, Any]] = []
    if new_root is not None:
        candidates.append(new_root)
    candidates.extend(e for e in new_related if isinstance(e, dict))

    id_index: dict[str, dict[str, Any]] = {}
    by_handle: dict[str, dict[str, Any]] = {}
    for entity in candidates:
        if entity.get("type") != ORGANIZATION_TYPE:
            continue
        entity_id = entity.get("id")
        if isinstance(entity_id, str) and entity_id:
            id_index[entity_id] = entity
        handle = _entity_github_org_handle(entity)
        if handle is not None and _entity_ror_id(entity) is None:
            by_handle.setdefault(handle, entity)
    repositories = [entity for entity in candidates if entity.get("type") == REPOSITORY_TYPE]

    warnings: list[str] = []
    synthesized_units: list[dict[str, Any]] = []
    folds: list[tuple[dict[str, Any], dict[str, Any], Relation]] = []

    for parent in candidates:
        if parent.get("type") != ORGANIZATION_TYPE:
            continue
        parent_id = parent.get("id")
        if not isinstance(parent_id, str) or not parent_id.startswith("https://ror.org/"):
            continue
        parent_handle = _entity_github_org_handle(parent)
        raw_handle = _raw_github_handle(parent)
        if parent_handle is None or raw_handle is None:
            continue
        relation = _carried_github_relation(parent)
        if relation is None:
            continue
        parent_label = f"{parent_id} ({parent.get('schema:name')})"

        if relation.kind == SAME:
            followers = parent.get(GITHUB_FOLLOWERS_KEY)
            if isinstance(followers, int) and not isinstance(parent.get("_followers_count"), int):
                parent["_followers_count"] = followers
            warnings.append(
                f"ROR organization {parent_label} is GitHub organization "
                f"'{parent_handle}' ({relation.reason}); kept the handle as its GitHub "
                "profile. The follower count has no canonical property and is "
                "kept on the raw GitHub profile only.",
            )
            # A separate entity for the same account (a unit made from the
            # handle earlier) is this organization too.
            twin = _github_unit_for_handle(
                parent, handle=parent_handle, unit_iri=github_org_iri(raw_handle) or "",
                id_index=id_index, by_handle=by_handle,
            )
            if twin is not None and twin is not parent and _entity_ror_id(twin) is None:
                folds.append((twin, parent, relation))
            continue

        # `pulse:githubOrganizationHandle` may arrive in either form, so derive
        # both explicitly rather than assuming. The strict Organization schema
        # requires the URL form (`^https://github\.com/...`) for the handle
        # property, while `schema:name` wants the bare handle — a display name
        # should never be a URL. `github_org_iri` is idempotent and
        # case-preserving, so it is safe for both forms.
        unit_iri = github_org_iri(raw_handle)
        if unit_iri is None:
            continue
        bare_handle = parse_github_org_iri(raw_handle) or raw_handle
        display_name = _github_display_name(parent)

        unit = _github_unit_for_handle(
            parent, handle=parent_handle, unit_iri=unit_iri,
            id_index=id_index, by_handle=by_handle,
        )
        if unit is None:
            unit = {
                "id": unit_iri,
                "type": ORGANIZATION_TYPE,
                "shacl": "pulse:OrganizationShape",
                "identifiers": {
                    GITHUB_HANDLE_KEY: unit_iri,
                    "uuid": str(uuid4()),
                },
                "idSource": GITHUB_HANDLE_KEY,
                "schema:name": display_name or bare_handle,
                GITHUB_HANDLE_KEY: unit_iri,
                "org:unitOf": [parent_id],
                "_stub": True,
            }
            synthesized_units.append(unit)
            id_index[unit_iri] = unit
            by_handle[parent_handle] = unit
            warnings.append(
                f"Synthesized github-only org unit {unit_iri} ('{unit['schema:name']}') "
                f"for ROR parent {parent_label}, which carried its handle with no "
                "`org:hasUnit` link (Imaging-Plaza/git-metadata-extractor issues #29/#33)."
                + ("" if display_name else " GitHub gave no display name; named it by its handle."),
            )
        unit_id = unit["id"]
        _add_to_has_unit(parent, unit_id)
        _set_unit_of(unit, parent_id)

        # The GitHub account's facts go with it (never overwrite the unit's).
        followers = parent.get(GITHUB_FOLLOWERS_KEY)
        if isinstance(followers, int) and not isinstance(unit.get(GITHUB_FOLLOWERS_KEY), int):
            unit[GITHUB_FOLLOWERS_KEY] = followers
        for key in _github_profile_fields():
            value = parent.pop(key, None)
            if not _empty(value) and _empty(unit.get(key)):
                unit[key] = value
        if _empty(unit.get(GITHUB_HANDLE_KEY)):
            unit[GITHUB_HANDLE_KEY] = unit_iri
        unit_identifiers = unit.setdefault("identifiers", {})
        if isinstance(unit_identifiers, dict) and _empty(unit_identifiers.get(GITHUB_HANDLE_KEY)):
            unit_identifiers[GITHUB_HANDLE_KEY] = unit_iri
        # A unit named by its handle takes the name GitHub displays.
        unit_display = _github_display_name(unit)
        unit_name = unit.get("schema:name")
        if unit_display and (
            not isinstance(unit_name, str)
            or unit_name.strip().casefold() in {parent_handle, unit_iri.casefold()}
        ):
            unit["schema:name"] = unit_display

        moved = _move_github_repositories(
            parent, unit, handle=parent_handle, repositories=repositories,
        )
        cleared = _strip_github_props(parent)
        what = ", ".join(cleared) or "no GitHub properties"
        if moved:
            what += f"; the repositories it owns on GitHub ({', '.join(moved)})"
        warnings.append(
            f"Demoted GitHub-derived properties from ROR parent {parent_id} to unit "
            f"{unit_id} (handle '{parent_handle}'): {what}. "
            + (
                f"The GitHub organization is a unit of {parent.get('schema:name')}, "
                f"not the organization itself ({relation.reason})."
                if relation.kind == UNIT
                else f"Weak unit link: {relation.reason}."
            ),
        )

    if synthesized_units:
        new_related = list(new_related) + synthesized_units
    if folds:
        new_root, new_related = _fold_github_organizations(
            new_root, new_related, folds, warnings,
        )

    return (
        AssembledOutput(
            root_entity=new_root if new_root is not None else assembled.root_entity,
            related_entities=new_related,
            excluded_entities=list(assembled.excluded_entities),
            warnings=list(assembled.warnings),
        ),
        warnings,
    )


def emit_fork_parent_stubs(
    assembled: AssembledOutput,
) -> tuple[AssembledOutput, list[str]]:
    """Materialize an upstream repository named by an explicit fork reference.

    The repository URL supplies its identifier, handle and display name.
    Authorship remains absent unless an existing upstream node supplies it.
    """
    new_root: dict[str, Any] | None = (
        deepcopy(assembled.root_entity)
        if isinstance(assembled.root_entity, dict)
        else None
    )
    new_related: list[Any] = [
        deepcopy(entity) if isinstance(entity, dict) else entity
        for entity in assembled.related_entities
    ]
    candidates: list[dict[str, Any]] = []
    if new_root is not None:
        candidates.append(new_root)
    candidates.extend(e for e in new_related if isinstance(e, dict))

    existing_ids: set[str] = set()
    for entity in candidates:
        eid = entity.get("id") or entity.get("@id")
        if isinstance(eid, str) and eid:
            existing_ids.add(eid)

    warnings: list[str] = []
    new_stubs: list[dict[str, Any]] = []

    for entity in candidates:
        if entity.get("type") != REPOSITORY_TYPE:
            continue
        fork_of = entity.get("pulse:isForkOf")
        target = fork_of.get("@id") if isinstance(fork_of, dict) else fork_of
        if not isinstance(target, str) or not target.startswith("https://github.com/"):
            continue
        if target in existing_ids:
            continue
        handle = target.removeprefix("https://github.com/").strip("/")
        if "/" not in handle:
            continue
        owner, repo_name = handle.split("/", maxsplit=1)
        if not (owner and repo_name):
            continue
        new_stubs.append(
            {
                "id": target,
                "type": REPOSITORY_TYPE,
                "shacl": "pulse:RepositoryShape",
                "identifiers": {
                    "pulse:githubRepositoryHandle": handle,
                    "uuid": str(uuid4()),
                },
                "idSource": "pulse:githubRepositoryHandle",
                "schema:name": repo_name,
                "pulse:githubRepositoryHandle": handle,
                "_stub": True,
            },
        )
        existing_ids.add(target)
        warnings.append(
            f"Inferred minimal SoftwareSourceCode stub for fork parent "
            f"{target!r} referenced by {entity.get('id')}.",
        )

    new_related.extend(new_stubs)

    return (
        AssembledOutput(
            root_entity=new_root if new_root is not None else assembled.root_entity,
            related_entities=new_related,
            excluded_entities=list(assembled.excluded_entities),
            warnings=list(assembled.warnings),
        ),
        warnings,
    )


def _article_date(article: dict[str, Any]) -> str | None:
    """Return the parseable ISO date string for an article, or None."""
    candidate = article.get("schema:datePublished")
    if not isinstance(candidate, str) or not candidate.strip():
        return None
    return candidate.strip()[:10]  # YYYY-MM-DD prefix is enough for comparison


def _membership_active_on(
    membership: dict[str, Any],
    iso_date: str,
) -> bool:
    """True when `iso_date` falls inside the membership's [begin, end] interval.

    Open-ended end (`time:hasEnd is None`) treated as still active. Missing
    begin disqualifies — we won't accept "from forever" as evidence.
    """
    begin = membership.get("time:hasBeginning")
    end = membership.get("time:hasEnd")
    if not isinstance(begin, str) or not begin.strip():
        return False
    if iso_date < begin[:10]:
        return False
    if isinstance(end, str) and end.strip() and iso_date > end[:10]:
        return False
    return True


def _membership_org_id(membership: dict[str, Any]) -> str | None:
    target = membership.get("org:organization")
    if isinstance(target, dict):
        return target.get("@id") if isinstance(target.get("@id"), str) else None
    return target if isinstance(target, str) else None


def _membership_person_id(membership: dict[str, Any]) -> str | None:
    # `_person_ref` is the internal field stamped by reconciliation;
    # fall back to parsing the composite @id (`personId__orgId`).
    person_ref = membership.get("_person_ref")
    if isinstance(person_ref, str) and person_ref.strip():
        return person_ref.strip()
    membership_id = membership.get("id") or membership.get("@id")
    if isinstance(membership_id, str) and "__" in membership_id:
        left, _ = membership_id.split("__", maxsplit=1)
        return left if left else None
    return None


def infer_article_source_organization(
    assembled: AssembledOutput,
) -> tuple[AssembledOutput, list[str]]:
    """Set `schema:sourceOrganization` on Articles that don't have one,
    by looking up which Organization each author was a member of on the
    article's publication date.

    Triggers only when the inference is unambiguous: across all the
    article's authors, exactly ONE Organization has at least one
    Membership active on the publication date. If two or more orgs are
    active (e.g. an author had a joint appointment plus a different
    author belonged to a third lab), we abstain — the rule_based pipeline
    refuses to guess.

    Why this is safe:
    - Memberships have already been filtered by the evidence floor
      (role OR dates required) in `_normalize_membership_entities`, so
      the input data is trustworthy.
    - We require the article to have a parseable `schema:datePublished`,
      a non-null `time:hasBeginning` on the membership, and a single
      resulting org. Each of those is a hard guard, not a heuristic.
    - The audit trail explains the inference per-article.

    Real-world example from deeplabcut/deeplabcut: article
    `10.1016/j.neuron.2022.08.022` (date 2022-11-16) has author Mackenzie
    Mathis whose only active Membership at that date is EPFL
    (`ror.org/02s376052`, 2020-08-01 → null). Source org gets stamped.
    """
    new_root: dict[str, Any] | None = (
        deepcopy(assembled.root_entity)
        if isinstance(assembled.root_entity, dict)
        else None
    )
    new_related: list[Any] = [
        deepcopy(e) if isinstance(e, dict) else e
        for e in assembled.related_entities
    ]
    candidates: list[dict[str, Any]] = []
    if new_root is not None:
        candidates.append(new_root)
    candidates.extend(e for e in new_related if isinstance(e, dict))

    memberships_by_person: dict[str, list[dict[str, Any]]] = {}
    org_ids: set[str] = set()
    for entity in candidates:
        etype = entity.get("type") or entity.get("@type")
        types = etype if isinstance(etype, list) else [etype] if isinstance(etype, str) else []
        if any("Membership" in str(t) for t in types):
            pid = _membership_person_id(entity)
            if pid:
                memberships_by_person.setdefault(pid, []).append(entity)
            continue
        if any("Organization" in str(t) for t in types):
            oid = entity.get("id") or entity.get("@id")
            if isinstance(oid, str):
                org_ids.add(oid)

    warnings: list[str] = []

    for article in candidates:
        etype = article.get("type") or article.get("@type")
        types = etype if isinstance(etype, list) else [etype] if isinstance(etype, str) else []
        if not any("ScholarlyArticle" in str(t) for t in types):
            continue
        existing = article.get("schema:sourceOrganization")
        if existing is not None and existing != "":
            continue
        article_date = _article_date(article)
        if article_date is None:
            continue
        authors = article.get("schema:author") or []
        if isinstance(authors, str):
            authors = [authors]
        author_ids: list[str] = []
        for a in authors:
            aid = a.get("@id") if isinstance(a, dict) else a
            if isinstance(aid, str) and aid:
                author_ids.append(aid)
        if not author_ids:
            continue

        active_org_ids: set[str] = set()
        for author_id in author_ids:
            for m in memberships_by_person.get(author_id, ()):
                if not _membership_active_on(m, article_date):
                    continue
                oid = _membership_org_id(m)
                if isinstance(oid, str) and oid in org_ids:
                    active_org_ids.add(oid)
        if len(active_org_ids) == 1:
            inferred_org = next(iter(active_org_ids))
            article["schema:sourceOrganization"] = inferred_org
            warnings.append(
                f"Inferred schema:sourceOrganization for article "
                f"{article.get('id') or article.get('@id')} → {inferred_org} "
                f"(unique author Membership active on {article_date}).",
            )

    return (
        AssembledOutput(
            root_entity=new_root if new_root is not None else assembled.root_entity,
            related_entities=new_related,
            excluded_entities=list(assembled.excluded_entities),
            warnings=list(assembled.warnings),
        ),
        warnings,
    )


__all__ = [
    "demote_github_props_to_units",
    "emit_fork_parent_stubs",
    "guarantee_repo_author",
    "infer_article_source_organization",
    "infer_github_handle_parents",
    "infer_org_units",
    "infer_owners",
    "validate_ownership",
]
