from __future__ import annotations

import asyncio
import hashlib
import re
import unicodedata
from copy import deepcopy
from typing import Any

from git_metadata_extractor.agents.models import (
    AgentResult,
    ProviderSet,
    generate_uuid,
    validate_permissive,
)
from git_metadata_extractor.canonicalization.github import (
    github_repo_iri,
    github_user_iri,
    split_github_handle_list,
)
from git_metadata_extractor.canonicalization.infoscience import infoscience_person_iri
from git_metadata_extractor.canonicalization.orcid import orcid_iri
from git_metadata_extractor.mapping import map_fields
from git_metadata_extractor.providers.base import ProviderError, ProviderNotFoundError

HASH_LENGTH = 12
HASHED_LOCAL_PART_PATTERN = re.compile(r"^[0-9a-f]{12}$|^[0-9a-f]{64}$", re.IGNORECASE)


def _normalize_orcid(orcid_value: Any) -> str | None:
    """Return the canonical ORCID URL via the shared helper. v3.0.0:
    Person entity ORCID fields (`identifiers.pulse:orcid`,
    `pulse:orcidIdentifier`, and the `@id` when ORCID wins the
    hierarchy) all use the `https://orcid.org/<bare>` URL form."""
    return orcid_iri(orcid_value)


def _anonymize_email(email: Any) -> str | None:
    if not isinstance(email, str) or "@" not in email:
        return None
    local_part, domain = email.split("@", maxsplit=1)
    if not local_part or not domain:
        return None
    if HASHED_LOCAL_PART_PATTERN.fullmatch(local_part):
        return email
    hashed_local = hashlib.sha256(local_part.encode("utf-8")).hexdigest()[:HASH_LENGTH]
    return f"{hashed_local}@{domain}"


_NAME_TOKEN_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]{2,}")


def _name_tokens(value: Any) -> set[str]:
    """Lowercase alphabetic tokens (≥2 chars). Used for similarity checks."""
    if not isinstance(value, str):
        return set()
    return {match.group(0).lower() for match in _NAME_TOKEN_RE.finditer(value)}


_FOLDED_NAME_TOKEN_RE = re.compile(r"[^\W\d_]{2,}")


def _folded_name_tokens(value: Any) -> set[str]:
    """Name tokens (≥2 letters) with accents and case folded away.

    "Rémy Dornier" and "Dornier, Remy" give the same tokens.
    """
    if not isinstance(value, str):
        return set()
    decomposed = unicodedata.normalize("NFKD", value)
    folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()
    return set(_FOLDED_NAME_TOKEN_RE.findall(folded))


def _infoscience_candidate_name_tokens(name: Any) -> set[str]:
    min_distinct_tokens = 2
    tokens = _folded_name_tokens(name)
    return tokens if len(tokens) >= min_distinct_tokens else set()


def _infoscience_person_key(item: dict[str, Any]) -> str:
    """What tells two Infoscience hits apart as persons."""
    for key in ("infosciencePersonIdentifier", "profileUrl"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return " ".join(sorted(_folded_name_tokens(item.get("name"))))


def _pick_best_infoscience_match(
    results: Any,
    *,
    candidate_name: str | None = None,
    candidate_orcid: str | None = None,
) -> dict[str, Any] | None:
    """Choose the Infoscience hit that is genuinely the same person.

    Accept only when there is **confirmable connective tissue** between
    the GitHub user we're enriching and the Infoscience record. Without
    a check, `infoscience.search_person` happily returns a relevance-
    ranked best guess for any query — including opaque github
    usernames like `3C111` for which Infoscience cheerfully proposes
    "Labourie, François" (real audit case from cmdoret/renku that
    leaked Statistics Botswana into the graph as a phantom affiliation).

    Acceptance hierarchy (return the first matching candidate):

    1. **ORCID match.** Same ORCID iD on both sides is deterministic;
       any other field can disagree.
    2. **Full name.** When the GitHub profile carries a multi-token
       human-readable name, every one of its ≥2-letter tokens must appear
       in the Infoscience hit's name (accents and case ignored): "Robert
       West" matches "West, Robert", not "West, Ryan". Single-token github
       display names (`3C111`, `gabyx`, `coreprocess`) are never enough.
       When hits for two or more distinct Infoscience persons qualify, the
       name does not tell them apart: abstain.
    3. **No accept.** Returning None is the safe default; downstream
       stages fall back to github metadata only.
    """
    if not isinstance(results, list):
        return None
    candidates = [item for item in results if isinstance(item, dict)]
    if not candidates:
        return None

    def _score(item: dict[str, Any]) -> float:
        score = item.get("score")
        return float(score) if isinstance(score, (int, float)) else -1.0

    candidates.sort(key=_score, reverse=True)

    normalized_orcid = candidate_orcid.strip() if isinstance(candidate_orcid, str) and candidate_orcid.strip() else None
    candidate_tokens = _infoscience_candidate_name_tokens(candidate_name)

    if normalized_orcid:
        for item in candidates:
            item_orcid = item.get("orcid")
            if isinstance(item_orcid, str) and item_orcid.strip() == normalized_orcid:
                return item

    if candidate_tokens:
        full_name_matches = [
            item for item in candidates
            if candidate_tokens <= _folded_name_tokens(item.get("name"))
        ]
        persons = {_infoscience_person_key(item) for item in full_name_matches}
        if len(persons) == 1:
            return full_name_matches[0]

    return None


def _orcid_search_hit_name_tokens(hit: dict[str, Any]) -> set[str]:
    """All lowercase name tokens advertised by an ORCID expanded-search hit."""
    parts: list[str] = []
    for key in ("given_names", "family_names", "credit_name"):
        value = hit.get(key)
        if isinstance(value, str):
            parts.append(value)
    for value in hit.get("other_names") or []:
        if isinstance(value, str):
            parts.append(value)
    return _name_tokens(" ".join(parts))


def _pick_best_orcid_search_hit(
    hits: Any,
    *,
    candidate_name: str | None,
    affiliation_hints: list[str],
) -> dict[str, Any] | None:
    """Choose an ORCID expanded-search hit that is confidently the same person.

    ORCID name search is high-recall / low-precision — many researchers
    share a name — and, unlike `get_person_by_orcid`, there is no ORCID iD
    to confirm against (that is exactly what we are discovering). So accept
    only an UNAMBIGUOUS result:

    1. **Full-name match** — every token of the candidate's (multi-token)
       name must appear in the hit's name fields. A single-token candidate
       name is never enough.
    2. Among full-name matches, accept only when exactly ONE distinct ORCID
       iD qualifies. When two or more do, try to break the tie with
       affiliation corroboration (a hit institution sharing a token with a
       known affiliation of the person); if that still leaves more than
       one, abstain.

    Returning None is the safe default — the same precision-first stance as
    `_pick_best_infoscience_match`.
    """
    if not isinstance(hits, list):
        return None
    candidate_tokens = _name_tokens(candidate_name)
    if len(candidate_tokens) < 2:
        return None

    full_name_matches: dict[str, dict[str, Any]] = {}
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        orcid_id = hit.get("orcid_id")
        if not isinstance(orcid_id, str) or not orcid_id:
            continue
        if candidate_tokens <= _orcid_search_hit_name_tokens(hit):
            full_name_matches.setdefault(orcid_id, hit)

    if len(full_name_matches) == 1:
        return next(iter(full_name_matches.values()))
    if len(full_name_matches) < 2:
        return None

    # Two or more same-name researchers — break the tie on affiliation.
    affiliation_tokens: set[str] = set()
    for hint in affiliation_hints:
        affiliation_tokens |= _name_tokens(hint)
    if not affiliation_tokens:
        return None
    corroborated: dict[str, dict[str, Any]] = {}
    for orcid_id, hit in full_name_matches.items():
        institution_tokens: set[str] = set()
        for institution in hit.get("institution_names") or []:
            if isinstance(institution, str):
                institution_tokens |= _name_tokens(institution)
        if institution_tokens & affiliation_tokens:
            corroborated[orcid_id] = hit
    if len(corroborated) == 1:
        return next(iter(corroborated.values()))
    return None


def _deduplicate_preserve_order(values: list[str]) -> list[str]:
    deduplicated: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value in seen:
            continue
        deduplicated.append(value)
        seen.add(value)
    return deduplicated


def _normalize_affiliation_entries(entries: Any) -> list[dict[str, str | None]]:
    if not isinstance(entries, list):
        return []

    normalized_entries: list[dict[str, str | None]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        organization = entry.get("organization")
        if not isinstance(organization, str) or not organization:
            continue
        normalized_entries.append(
            {
                "organization": organization,
                "department": (
                    entry.get("department")
                    if isinstance(entry.get("department"), str)
                    else None
                ),
                "role": entry.get("role") if isinstance(entry.get("role"), str) else None,
                "start_date": (
                    entry.get("start_date")
                    if isinstance(entry.get("start_date"), str)
                    else None
                ),
                "end_date": (
                    entry.get("end_date")
                    if isinstance(entry.get("end_date"), str)
                    else None
                ),
            },
        )
    return normalized_entries


def _person_schema_url(
    *,
    infoscience_match: dict[str, Any] | None,
    github_html_url: Any,
    resolved_id: str | None,
) -> str | None:
    """Pick a `schema:url` for the person, avoiding the self-loop case.

    Prefers the Infoscience profile URL when an Infoscience match is
    available. Falls back to the GitHub profile URL — except when the
    Person's `@id` IS that same GitHub profile URL (the most common
    case: `id = https://github.com/<login>` and the GitHub user record
    reports the same `html_url`). Emitting `schema:url` pointing at
    your own `@id` is a tautological self-loop that bloats the graph
    without carrying information (audit observed 1505 such loops).
    """
    if infoscience_match:
        profile_url = infoscience_match.get("profileUrl")
        if isinstance(profile_url, str) and profile_url.strip():
            return profile_url
    if isinstance(github_html_url, str) and github_html_url.strip():
        candidate = github_html_url.strip()
        if isinstance(resolved_id, str) and candidate == resolved_id.strip():
            return None
        return candidate
    return None


def _resolve_username(context: dict[str, Any]) -> str:
    for key in ("username", "github_username"):
        value = context.get(key)
        if isinstance(value, str) and value:
            return value
    message = "Person context is missing a GitHub username"
    raise ValueError(message)


class PersonAgentV2:
    """Person agent wrapper with permissive output validation."""

    async def run(  # noqa: C901, PLR0912, PLR0915
        self,
        context: dict[str, Any],
        providers: ProviderSet,
    ) -> AgentResult:
        warnings: list[str] = []
        unavailable_providers: list[str] = []
        username = _resolve_username(context)
        # Provider methods are synchronous; keep their I/O off the event loop
        # so the orchestrator's bounded fan-out and cancellation can run.
        github_user = await asyncio.to_thread(providers.github.get_user, username)

        # Profile README (`<user>/<user>`'s README) — the richest free-text
        # self-description GitHub exposes for a user. Fetched directly
        # alongside the user profile; stamped as internal `_profile_readme`.
        person_profile_readme: str | None = None
        try:
            _profile_readme = await asyncio.to_thread(
                providers.github.get_profile_readme,
                username,
                is_organization=False,
            )
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"Profile README fetch failed: {exc}")
            _profile_readme = ""
        if isinstance(_profile_readme, str) and _profile_readme.strip():
            person_profile_readme = _profile_readme.strip()

        orcid_record: Any | None = None
        orcid_identifier_hint = _normalize_orcid(context.get("orcid")) or _normalize_orcid(
            github_user.get("orcid"),
        )

        if providers.orcid and orcid_identifier_hint:
            try:
                orcid_record = await asyncio.to_thread(
                    providers.orcid.get_person_by_orcid, orcid_identifier_hint,
                )
            except (ProviderNotFoundError, ValueError) as exc:
                warnings.append(f"ORCID lookup failed: {exc}")
        elif not providers.orcid:
            warnings.append("ORCID provider not configured for person enrichment")

        infoscience_match: dict[str, Any] | None = None
        candidate_name = github_user.get("name") or context.get("person_query")
        if not providers.infoscience:
            warnings.append("Infoscience provider not configured for person enrichment")
        elif orcid_identifier_hint or _infoscience_candidate_name_tokens(candidate_name):
            search_query = (
                context.get("person_query")
                or github_user.get("name")
                or username
            )
            try:
                infoscience_results = await asyncio.to_thread(
                    providers.infoscience.search_person, str(search_query),
                )
            except ProviderError as exc:
                warnings.append(f"Infoscience person enrichment failed: {exc}")
                unavailable_providers.append("infoscience")
            else:
                # Acceptance is gated on ORCID equality or a full, unambiguous
                # match of the GitHub profile name; without that, an opaque
                # github handle ("3C111", "gabyx") would resolve to whichever
                # person Infoscience scores highest for that string, dragging
                # phantom affiliations along. See `_pick_best_infoscience_match`
                # for the rule.
                infoscience_match = _pick_best_infoscience_match(
                    infoscience_results,
                    candidate_name=candidate_name if isinstance(candidate_name, str) else None,
                    candidate_orcid=orcid_identifier_hint,
                )
                if infoscience_results and infoscience_match is None:
                    warnings.append(
                        f"Infoscience search returned {len(infoscience_results)} hits for "
                        f"{search_query!r} but none confirmed by ORCID or by one "
                        "unambiguous full-name match; "
                        "skipping enrichment to avoid phantom affiliations.",
                    )

        # Proactive ORCID discovery. The hint-based lookup above only fires
        # when an ORCID was already in the context or the GitHub profile —
        # almost never true — so persons came back with no ORCID at all.
        # When no hint was available but the person was confidently anchored
        # to an Infoscience identity, search ORCID by the (now confirmed)
        # name. ORCID name search is high-recall / low-precision, so
        # `_pick_best_orcid_search_hit` accepts only a UNIQUE full-name
        # match; without an Infoscience match we do not guess, to avoid
        # attaching a stranger's ORCID iD.
        discovered_orcid: str | None = None
        if providers.orcid and not orcid_identifier_hint and infoscience_match:
            discovery_name = (
                infoscience_match.get("name")
                or github_user.get("name")
                or context.get("person_query")
                or username
            )
            affiliation_hints = [
                value
                for value in (infoscience_match.get("affiliations") or [])
                if isinstance(value, str) and value
            ]
            if isinstance(github_user.get("company"), str) and github_user["company"]:
                affiliation_hints.append(github_user["company"])
            orcid_search_hits: Any = []
            try:
                orcid_search_hits = await asyncio.to_thread(
                    providers.orcid.search_persons, str(discovery_name),
                )
            except (ProviderNotFoundError, ValueError) as exc:
                warnings.append(f"ORCID discovery search failed: {exc}")
            discovered_hit = _pick_best_orcid_search_hit(
                orcid_search_hits,
                candidate_name=discovery_name if isinstance(discovery_name, str) else None,
                affiliation_hints=affiliation_hints,
            )
            discovered_orcid = _normalize_orcid(
                discovered_hit.get("orcid_id") if discovered_hit else None,
            )
            if discovered_orcid:
                warnings.append(
                    f"Discovered ORCID {discovered_orcid} for {discovery_name!r} "
                    "via name + affiliation search (no ORCID was provided in "
                    "context or the GitHub profile).",
                )
                if orcid_record is None:
                    try:
                        orcid_record = await asyncio.to_thread(
                            providers.orcid.get_person_by_orcid,
                            discovered_orcid,
                        )
                    except (ProviderNotFoundError, ValueError) as exc:
                        warnings.append(
                            f"ORCID record fetch failed after discovery: {exc}",
                        )

        normalized_orcid = (
            _normalize_orcid(
                (orcid_record or {}).get("orcid_id") if orcid_record else None,
            )
            or _normalize_orcid((infoscience_match or {}).get("orcid"))
            or discovered_orcid
        )
        if not normalized_orcid and not providers.orcid:
            normalized_orcid = orcid_identifier_hint
        # v3.0.0: stamp Infoscience IDs in canonical URL form
        # (`https://infoscience.epfl.ch/entities/person/<uuid>`). The
        # helper tolerates bare-UUID input from upstream catalog data.
        infoscience_id = infoscience_person_iri(
            (infoscience_match or {}).get("infosciencePersonIdentifier")
            if infoscience_match
            else None,
        )
        raw_github_login = github_user.get("login")
        # v3.0.0: pulse:githubUsername stores the canonical GitHub
        # profile URL `https://github.com/<handle>`. The bare login is
        # kept locally for cross-referencing into repository handles.
        github_username = github_user_iri(raw_github_login)
        uuid_value = context.get("uuid")
        if not isinstance(uuid_value, str) or not uuid_value.strip():
            uuid_value = generate_uuid()

        identifier_hierarchy: list[tuple[str, str | None]] = [
            ("pulse:orcid", normalized_orcid),
            ("pulse:infosciencePersonIdentifier", infoscience_id if isinstance(infoscience_id, str) else None),
            ("pulse:githubUsername", github_username if isinstance(github_username, str) else None),
            ("uuid", uuid_value),
        ]
        id_source, resolved_id = next(
            (identifier, value)
            for identifier, value in identifier_hierarchy
            if value
        )

        affiliations: list[str] = []
        if orcid_record and isinstance(orcid_record.get("affiliations"), list):
            affiliations.extend(
                [item for item in orcid_record["affiliations"] if isinstance(item, str)],
            )
        if infoscience_match and isinstance(infoscience_match.get("affiliations"), list):
            affiliations.extend(
                [item for item in infoscience_match["affiliations"] if isinstance(item, str)],
            )
        if isinstance(github_user.get("company"), str) and github_user["company"]:
            # "@TheochemUI, @lab-cosmo, @metatensor" names three organizations,
            # not one: fan each handle out as its own affiliation so each gets
            # its own organization (and is resolved like a single "@handle").
            company = github_user["company"]
            affiliations.extend(split_github_handle_list(company) or [company])
        affiliations = _deduplicate_preserve_order(affiliations)

        membership_ids = [f"{resolved_id}_{affiliation}" for affiliation in affiliations]
        repository_ownership = []
        source_repositories = context.get("source_repositories")
        if isinstance(source_repositories, list):
            repository_ownership = [
                repository
                for repository in source_repositories
                if isinstance(repository, str) and repository
            ]
        repositories = github_user.get("repositories")
        if not repository_ownership and isinstance(repositories, list) and isinstance(raw_github_login, str):
            # v3.0.0: ownership uses the canonical repo URL.
            repository_ownership = [
                github_repo_iri(f"{raw_github_login}/{repo_name}") or f"{raw_github_login}/{repo_name}"
                for repo_name in repositories
                if isinstance(repo_name, str) and repo_name
            ]
        email = _anonymize_email(
            context.get("email") or github_user.get("email"),
        )

        payload = map_fields(
            "agent.person",
            {
                "id": resolved_id,
                "identifiers_pulse_orcid": normalized_orcid,
                "identifiers_pulse_infosciencePersonIdentifier": infoscience_id,
                "identifiers_pulse_githubUsername": github_username,
                "identifiers_uuid": uuid_value,
                "idSource": id_source,
                "name": (orcid_record or {}).get("name")
                or (infoscience_match or {}).get("name")
                or github_user.get("name")
                or username,
                "url": _person_schema_url(
                    infoscience_match=infoscience_match,
                    github_html_url=github_user.get("html_url"),
                    resolved_id=resolved_id,
                ),
                "githubUsername": github_username,
                "orcidIdentifier": normalized_orcid,
                "infosciencePersonIdentifier": infoscience_id,
                "hasMembership": membership_ids,
                "hasContribution": _deduplicate_preserve_order(
                    [
                        contribution
                        for contribution in context.get("contributions", [])
                        if isinstance(contribution, str)
                    ]
                    if isinstance(context.get("contributions"), list)
                    else [],
                ),
                "owns": repository_ownership,
            },
        )
        if email is not None:
            payload["schema:email"] = email

        # Internal profile metadata: not in the v2 ontology yet, so
        # written under the `_` convention (stripped before SHACL /
        # JSON-LD output). Lets the LLM refiners + downstream consumers
        # see the rich GitHub / ORCID profile without losing the data
        # to validation. ORCID profile fields are also surfaced here.
        github_profile_fields = map_fields(
            "github.person", {**github_user, "profile_readme": person_profile_readme},
        )
        for key, value in github_profile_fields.items():
            if value not in (None, "", []):
                payload[key] = value

        # ORCID record extras (when the person was matched to an ORCID).
        if isinstance(orcid_record, dict):
            payload.update(map_fields("orcid.person", orcid_record))

        # Infoscience profile extras (when matched).
        if isinstance(infoscience_match, dict):
            payload.update(map_fields("infoscience.person", infoscience_match))

        overrides = context.get("agent_overrides")
        if isinstance(overrides, dict):
            payload.update(overrides)

        raw_output = deepcopy(payload)
        validated_payload, validation_warnings = validate_permissive(
            payload,
            schema_name="person",
        )
        warnings.extend(validation_warnings)

        derivation_stats = {
            "person_id": validated_payload.get("id"),
            # Derivation breadcrumb keeps the bare login for readability;
            # canonical URL lives on `pulse:githubUsername`.
            "github_username": raw_github_login,
            "source_repositories": deepcopy(repository_ownership),
            "affiliation_names": deepcopy(affiliations),
            "orcid_affiliations": _normalize_affiliation_entries(
                (orcid_record or {}).get("employment") if isinstance(orcid_record, dict) else [],
            )
            + _normalize_affiliation_entries(
                (orcid_record or {}).get("education") if isinstance(orcid_record, dict) else [],
            ),
            "infoscience_affiliations": deepcopy(
                [
                    affiliation
                    for affiliation in (infoscience_match or {}).get("affiliations", [])
                    if isinstance(affiliation, str) and affiliation
                ],
            )
            if isinstance(infoscience_match, dict)
            else [],
            "membership_ids": deepcopy(
                [
                    membership
                    for membership in validated_payload.get("org:hasMembership", [])
                    if isinstance(membership, str)
                ],
            ),
            "contribution_ids": deepcopy(
                [
                    contribution
                    for contribution in validated_payload.get("pulse:hasContribution", [])
                    if isinstance(contribution, str)
                ],
            ),
        }

        return AgentResult(
            data=validated_payload,
            warnings=warnings,
            raw_output=raw_output,
            stats={"derivation": derivation_stats, "unavailable_providers": unavailable_providers},
        )
