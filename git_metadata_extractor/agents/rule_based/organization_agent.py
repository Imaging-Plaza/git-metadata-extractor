from __future__ import annotations

import asyncio
import re
from copy import deepcopy
from typing import Any

from git_metadata_extractor.agents.models import (
    AgentResult,
    ProviderSet,
    generate_uuid,
    validate_permissive,
)
from git_metadata_extractor.canonicalization.github_ror_identity import (
    SAME,
    UNIT,
    classify_github_organization,
    ror_names_from_record,
    ror_record_snapshot,
)
from git_metadata_extractor.canonicalization.organization_evidence import (
    namesake_parent,
    organization_kind_conflict,
    organization_name_distance,
    organization_name_matches,
    organization_shared_words,
    organization_unexplained_words,
    organization_website_matches,
)
from git_metadata_extractor.mapping import load_policy, map_fields
from git_metadata_extractor.providers.base import ProviderError, ProviderNotFoundError


def _resolve_org_name(context: dict[str, Any]) -> str:
    for key in ("org_name", "organization", "github_organization_handle"):
        value = context.get(key)
        if isinstance(value, str) and value:
            return value
    message = "Organization context is missing a GitHub organization handle"
    raise ValueError(message)


_ORG_TOKEN_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]{2,}")
_ACRONYM_TOKEN_RE = re.compile(r"[A-Za-z]{2,}")


def _org_name_tokens(value: Any) -> set[str]:
    """Lowercase alphabetic tokens (≥2 chars). Splits camelCase and
    snake/kebab variants so `EPFL-Open-Science` and `EPFL Open Science`
    both yield {epfl, open, science}."""
    if not isinstance(value, str):
        return set()
    cleaned = re.sub(r"([a-z])([A-Z])", r"\1 \2", value)
    return {match.group(0).lower() for match in _ORG_TOKEN_RE.finditer(cleaned)}


def _org_record_tokens(record: dict[str, Any]) -> set[str]:
    """Aggregate name + aliases + acronyms into a single token set so
    ROR matches by alias (e.g. `EPFL` for "École Polytechnique Fédérale
    de Lausanne") are recognised."""
    tokens: set[str] = set()
    tokens |= _org_name_tokens(record.get("name"))
    for key in ("aliases", "acronyms", "labels"):
        value = record.get(key)
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    tokens |= _org_name_tokens(item)
                elif isinstance(item, dict):
                    label = item.get("label") or item.get("value")
                    if isinstance(label, str):
                        tokens |= _org_name_tokens(label)
    return tokens


def _pick_best_orgunit_match(
    results: Any,
    *,
    candidate_name: str | None = None,
) -> dict[str, Any] | None:
    """Return the first Infoscience org unit the candidate name identifies.

    One shared word is not identity: "EPFL" appears in the name of many units,
    and accepting the first of them turned the whole school into its finance
    institute. The unit's full name, alias or acronym has to match.
    """
    if not isinstance(results, list) or not candidate_name:
        return None
    return next(
        (
            item
            for item in results
            if isinstance(item, dict) and organization_name_matches(item, candidate_name)
        ),
        None,
    )


def _suggests_swiss_organization(results: Any, *, candidate_name: str | None) -> bool:
    """Whether any Infoscience unit shares a word with the candidate name.

    Too weak to identify a unit, but enough to prefer a Swiss ROR record when
    an acronym is ambiguous (SDSC)."""
    if not isinstance(results, list):
        return False
    tokens = _org_name_tokens(candidate_name)
    return any(
        _org_record_tokens(item) & tokens for item in results if isinstance(item, dict)
    )


def _select_ror_match(  # noqa: C901, PLR0911, PLR0913 - one decision, kept readable in one place
    ror_matches: list[dict[str, Any]],
    *,
    country_bias: str | None,
    warnings: list[str],
    ror_query: str,
    homepage: str | None = None,
    local_only: bool = False,
) -> dict[str, Any] | None:
    """Return the ROR record the query names, or None.

    With ``local_only``, a record outside ``country_bias`` is never taken: an
    EPFL unit's name from Infoscience ("NLP") is not the National Library of
    the Philippines, whose acronym it is.

    A record qualifies when its website does not conflict with the homepage,
    one of its own names or acronyms appears in the query, and it accounts for
    every distinctive word of the query: "Marie Curie" does not name
    "Université Pierre et Marie Curie". The search ranks namesakes in no
    useful order, so of the qualifying records the one whose name adds the
    fewest words to the query is taken, and a tie between several (records
    sharing a name or the query's acronym) returns nothing unless a website
    or the text's own words settle it ("Universität Heidelberg" shares a word
    with the German university's German name, not with the American one).
    Names compare across languages ("Universität" is "University"); a text
    that names a university, school or hospital never takes a record that is
    none (the company "Heidelberg (Poland)"). National branches of one
    organisation ("BASF (Norway)", "BASF (Canada)") are no tie: the caller
    lifts the branch to the parent. With ``country_bias``, only qualifying records in that
    country are considered when there are any; when that country has
    candidates and none qualifies, nothing is returned.
    """
    records = [record for record in ror_matches or [] if isinstance(record, dict)]
    if not records:
        return None

    def _website(record: dict[str, Any]) -> bool | None:
        return organization_website_matches(homepage, record)

    handle = ror_query.strip().startswith("@")

    def _qualifies(record: dict[str, Any]) -> bool:
        website = _website(record)
        if (
            website is False
            or organization_kind_conflict(record, ror_query)
            or not organization_name_matches(
                record, ror_query, allow_generic_exact=website is True,
            )
        ):
            return False
        if handle and website is not True and not organization_name_matches({**record, "acronyms": []}, ror_query):
            # "@line" is the Japanese company's GitHub account, and LINE a
            # French laboratory's acronym: a handle that only spells an
            # acronym needs the website too, as `classify_github_organization`
            # requires of a GitHub organisation.
            return False
        return website is True or not organization_unexplained_words(record, ror_query)

    def _country(record: dict[str, Any]) -> str | None:
        country = record.get("country")
        return country.get("country_code") if isinstance(country, dict) else None

    qualified = [record for record in records if _qualifies(record)]
    pool = qualified
    if country_bias:
        local = [record for record in records if _country(record) == country_bias]
        local_qualified = [record for record in qualified if _country(record) == country_bias]
        if local and not local_qualified:
            warnings.append(
                f"ROR country-bias hit for {ror_query!r} "
                f"({local[0].get('id')}) lacks consistent name and website evidence; "
                "skipping enrichment to avoid a phantom organisation.",
            )
            return None
        if local_qualified:
            pool = local_qualified
            if local_qualified[0] is not records[0]:
                warnings.append(
                    f"ROR country-bias applied for {ror_query!r}: "
                    f"skipping top hit {records[0].get('id')} (country != {country_bias}) "
                    f"in favour of {local_qualified[0].get('id')}.",
                )
        elif qualified and local_only:
            warnings.append(
                f"{ror_query!r} names a unit of an institution in {country_bias}; "
                f"no ROR record there fits it, and {qualified[0].get('id')} "
                f"(country={_country(qualified[0])}) cannot be it.",
            )
            return None
        elif qualified:
            warnings.append(
                f"ROR country-bias requested ({country_bias}) for {ror_query!r} "
                f"but no match in that country; falling back to "
                f"{qualified[0].get('id')} (country={_country(qualified[0])}).",
            )
    if not pool:
        warnings.append(
            f"ROR top hit for {ror_query!r} ({records[0].get('id')}) "
            "lacks consistent name and website evidence; skipping enrichment "
            "to avoid a phantom organisation.",
        )
        return None
    distance = {id(record): organization_name_distance(record, ror_query) for record in pool}
    closest = [record for record in pool if distance[id(record)] == min(distance.values())]
    confirmed = [record for record in closest if _website(record) is True]
    if confirmed:
        return confirmed[0]
    # Namesakes: the one that shares the text's own words, in its language.
    shared = {id(record): organization_shared_words(record, ror_query) for record in closest}
    closest = [record for record in closest if shared[id(record)] == max(shared.values())]
    if distance[id(closest[0])] == 0 and len({_namesake_root(record, ror_query) for record in closest}) == 1:
        # National branches of one organisation ("BASF (Norway)", "BASF
        # (Canada)"): the caller takes the organisation they belong to. Only
        # when the text is that organisation's name: "Akka" is not "Akka
        # Technologies", whichever of its branches.
        return next(
            (record for record in closest if namesake_parent(record, ror_query) is None),
            closest[0],
        )
    if len({record.get("id") for record in closest}) > 1:
        warnings.append(
            f"ROR records {', '.join(str(record.get('id')) for record in closest[:3])} "
            f"fit {ror_query!r} equally; skipping enrichment to avoid a "
            "phantom organisation.",
        )
        return None
    return closest[0]


def _namesake_root(record: dict[str, Any], query: str) -> Any:
    parent = namesake_parent(record, query)
    return parent.get("id") if parent else record.get("id")


async def _lift_to_namesake_parent(  # noqa: PLR0913 - one keyword per piece of evidence
    ror_record: dict[str, Any],
    *,
    providers: Any,
    ror_query: str,
    country: str | None,
    warnings: list[str],
    homepage: Any = None,
) -> dict[str, Any]:
    """The record of the organisation a national branch belongs to, when the
    text names the organisation and not the branch; the branch otherwise.
    A website that is the branch's and not the parent's names the branch."""
    parent = namesake_parent(ror_record, ror_query, country=country)
    if parent is None:
        return ror_record
    try:
        record = await asyncio.to_thread(providers.ror.get_organization, parent["id"])
    except ProviderError as exc:
        warnings.append(f"ROR parent {parent['id']} of {ror_record.get('id')} not fetched: {exc}")
        return ror_record
    if not isinstance(record, dict) or not record.get("id"):
        return ror_record
    if (
        organization_website_matches(homepage, ror_record) is True
        and organization_website_matches(homepage, record) is not True
    ):
        warnings.append(
            f"ROR {ror_record.get('id')} ({ror_record.get('name')}) is a national branch, kept: "
            f"the website {homepage} is the branch's, not its parent's.",
        )
        return ror_record
    warnings.append(
        f"ROR {ror_record.get('id')} ({ror_record.get('name')}) is a national branch; "
        f"{ror_query!r} does not name its country, so the organisation is its parent "
        f"{record.get('id')} ({record.get('name')}).",
    )
    return record


def _classify_organization_type(ror_types: list[str]) -> str | None:
    return load_policy("policies.extraction").classify_organization(ror_types)


def _github_ror_decision(
    github_org: dict[str, Any],
    ror_record: dict[str, Any],
    warnings: list[str],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Settle what a ROR record found by name means for a GitHub organisation.

    Returns ``(ror_record, parent_candidate, relation_stamp)``. The record is
    kept as the organisation's identity only when the GitHub account is that
    organisation (github.com/epfl is EPFL). When the account belongs to a part
    of it (github.com/epfl-dlab), the GitHub organisation keeps its own
    identity, name and repositories, and the record becomes the parent a later
    stage attaches through ``org:unitOf``. When nothing relates the two, the
    name search found a namesake and the match is dropped.
    """
    login = github_org.get("login")
    relation = classify_github_organization(
        handle=login,
        display_name=github_org.get("name"),
        description=github_org.get("description"),
        website=github_org.get("blog"),
        location=github_org.get("location"),
        ror=ror_names_from_record(ror_record),
    )
    stamp = {
        "handle": login.casefold(),
        "ror": ror_record.get("id"),
        "relation": relation.kind,
        "reason": relation.reason,
    }
    if relation.kind == SAME:
        return ror_record, None, stamp
    label = f"{ror_record.get('id')} ({ror_record.get('name')})"
    if relation.kind == UNIT:
        warnings.append(
            f"GitHub organization {login!r} is a unit of ROR {label}, not the "
            f"organization itself ({relation.reason}); keeping the GitHub "
            "organization as its own entity and owner, with the ROR record as its parent.",
        )
        return None, ror_record_snapshot(ror_record), stamp
    warnings.append(
        f"ROR {label} was found for GitHub organization {login!r}, but {relation.reason}; "
        "not linking them.",
    )
    return None, None, stamp


class OrganizationAgentV2:
    """Organization agent wrapper with permissive output validation."""

    async def run(  # noqa: C901, PLR0912, PLR0915
        self,
        context: dict[str, Any],
        providers: ProviderSet,
    ) -> AgentResult:
        warnings: list[str] = []
        unavailable_providers: list[str] = []
        org_name = _resolve_org_name(context)
        github_lookup_enabled = context.get("github_lookup_enabled")
        if not isinstance(github_lookup_enabled, bool):
            github_lookup_enabled = True

        # A profile-style "@handle" names the GitHub account `handle`; GitHub's
        # API knows no "@". Free text that is no handle is looked up unchanged.
        from git_metadata_extractor.canonicalization.github import (  # noqa: PLC0415
            parse_github_org_iri,
        )

        github_login = parse_github_org_iri(org_name) or org_name
        github_org: dict[str, Any] = {}
        if github_lookup_enabled:
            github_org = await asyncio.to_thread(providers.github.get_organization, github_login)

        # Profile README (`<org>/.github/profile/README.md`) — the richest
        # free-text "what is this org" text GitHub exposes. Fetched directly
        # alongside the org profile (like `get_organization` above); read by
        # downstream agents, notably the ROR parent selector.
        org_profile_readme: str | None = None
        if github_lookup_enabled:
            try:
                readme = await asyncio.to_thread(
                    providers.github.get_profile_readme,
                    github_login,
                    is_organization=True,
                )
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"Profile README fetch failed: {exc}")
                readme = ""
            if isinstance(readme, str) and readme.strip():
                org_profile_readme = readme.strip()

        # Infoscience first: when it returns a hit, the org is by definition
        # from the EPFL/Swiss universe and we bias the subsequent ROR lookup
        # toward `country_code = "CH"` to avoid acronym collisions (the
        # canonical example is "SDSC", which top-ranks San Diego Supercomputer
        # Center in ROR's global index instead of the Swiss Data Science
        # Center).
        infoscience_match: dict[str, Any] | None = None
        swiss_hint = False
        if providers.infoscience:
            infoscience_query = context.get("infoscience_query") or github_org.get("name") or org_name
            try:
                infoscience_results = await asyncio.to_thread(
                    providers.infoscience.search_orgunit, str(infoscience_query),
                )
            except ProviderError as exc:
                warnings.append(f"Infoscience organization enrichment failed: {exc}")
                unavailable_providers.append("infoscience")
            else:
                infoscience_match = _pick_best_orgunit_match(
                    infoscience_results,
                    candidate_name=str(infoscience_query),
                )
                swiss_hint = _suggests_swiss_organization(
                    infoscience_results,
                    candidate_name=str(infoscience_query),
                )
                if infoscience_results and infoscience_match is None:
                    warnings.append(
                        f"Infoscience orgunit search returned {len(infoscience_results)} hits for "
                        f"{infoscience_query!r} but none match its name; skipping enrichment.",
                    )
        else:
            warnings.append("Infoscience provider not configured for organization enrichment")
        # A person's Infoscience affiliation is an EPFL unit, whatever the
        # orgunit search made of it.
        epfl_unit = context.get("epfl_unit") is True
        swiss_hint = swiss_hint or epfl_unit

        ror_record: dict[str, Any] | None = None
        ror_parent_candidate: dict[str, Any] | None = None
        github_ror_relation: dict[str, Any] | None = None
        if providers.ror:
            ror_id_hint = context.get("ror_id")
            try:
                if isinstance(ror_id_hint, str) and ror_id_hint:
                    ror_record = await asyncio.to_thread(providers.ror.get_organization, ror_id_hint)
                else:
                    ror_query = (
                        context.get("ror_query")
                        or github_org.get("name")
                        or github_org.get("login")
                        or org_name
                    )
                    ror_matches = await asyncio.to_thread(
                        providers.ror.search_organizations,
                        str(ror_query),
                    )
                    if ror_matches:
                        ror_record = _select_ror_match(
                            ror_matches,
                            country_bias="CH" if swiss_hint else None,
                            warnings=warnings,
                            ror_query=str(ror_query),
                            homepage=github_org.get("blog"),
                            local_only=epfl_unit,
                        )
                    if isinstance(ror_record, dict):
                        ror_record = await _lift_to_namesake_parent(
                            ror_record,
                            providers=providers,
                            ror_query=str(ror_query),
                            country="CH" if swiss_hint else None,
                            warnings=warnings,
                            homepage=github_org.get("blog"),
                        )
                    # A record found by name for a GitHub organisation may be
                    # the organisation or the institution one of its labs
                    # belongs to; only the first may take its identity.
                    login = github_org.get("login")
                    if isinstance(ror_record, dict) and isinstance(login, str) and login:
                        ror_record, ror_parent_candidate, github_ror_relation = (
                            _github_ror_decision(github_org, ror_record, warnings)
                        )
            except ProviderNotFoundError as exc:
                warnings.append(f"ROR lookup failed: {exc}")
        else:
            warnings.append("ROR provider not configured for organization enrichment")

        from git_metadata_extractor.canonicalization.github import github_org_iri
        from git_metadata_extractor.canonicalization.infoscience import (
            infoscience_org_iri,
        )

        ror_id = ror_record.get("id") if isinstance(ror_record, dict) else None
        # v3.0.0: stamp Infoscience IDs in canonical URL form
        # (`https://infoscience.epfl.ch/entities/orgunit/<uuid>`). The
        # helper tolerates bare-UUID input.
        infoscience_id = infoscience_org_iri(
            infoscience_match.get("infoscienceOrgUnitIdentifier")
            if isinstance(infoscience_match, dict)
            else None,
        )
        github_handle: str | None = None
        returned_login = github_org.get("login")
        if isinstance(returned_login, str) and returned_login:
            github_handle = returned_login
        elif github_lookup_enabled:
            github_handle = github_login
        uuid_value = context.get("uuid")
        if not isinstance(uuid_value, str) or not uuid_value.strip():
            uuid_value = generate_uuid()

        # v3.0.0: pulse:githubOrganizationHandle is the canonical
        # `https://github.com/<handle>` URL.
        github_handle_url = github_org_iri(github_handle)

        identifier_hierarchy: list[tuple[str, str | None]] = [
            ("pulse:ror", ror_id if isinstance(ror_id, str) else None),
            (
                "pulse:infoscienceOrganizationIdentifier",
                infoscience_id if isinstance(infoscience_id, str) else None,
            ),
            ("pulse:githubOrganizationHandle", github_handle_url),
            ("uuid", uuid_value),
        ]
        id_source, resolved_id = next(
            (identifier, value)
            for identifier, value in identifier_hierarchy
            if value
        )

        ror_types = []
        if isinstance(ror_record, dict) and isinstance(ror_record.get("types"), list):
            ror_types = [item for item in ror_record["types"] if isinstance(item, str)]

        organization_type = _classify_organization_type(ror_types)
        resolved_name = (
            (ror_record or {}).get("name")
            or (infoscience_match or {}).get("name")
            or github_org.get("name")
            or org_name
        )
        parent_org = None
        has_units: list[str] = []
        if isinstance(ror_record, dict):
            relationships = ror_record.get("relationships")
            if isinstance(relationships, dict):
                parent_payload = relationships.get("parent")
                if isinstance(parent_payload, dict):
                    parent_id = parent_payload.get("id")
                    if isinstance(parent_id, str):
                        parent_org = parent_id
                children_payload = relationships.get("children")
                if isinstance(children_payload, list):
                    for child in children_payload:
                        if not isinstance(child, dict):
                            continue
                        child_id = child.get("id")
                        if isinstance(child_id, str):
                            has_units.append(child_id)

        if not parent_org and isinstance(infoscience_match, dict):
            parent_candidate = infoscience_match.get("parentOrganization")
            if isinstance(parent_candidate, str) and parent_candidate:
                parent_org = parent_candidate

        repositories = context.get("repositories")
        source_repositories = context.get("source_repositories")
        owns: list[str] = []
        if isinstance(source_repositories, list):
            # Only a GitHub account owns a repository on GitHub. An employer
            # known by name alone ("EPFL" in a contributor's profile) receives
            # the extracted repository as context, not as property: claiming it
            # made EPFL own epfl-dlab/GCD.
            owns = (
                [value for value in source_repositories if isinstance(value, str) and value]
                if github_handle
                else []
            )
        elif isinstance(repositories, list):
            owns = [value for value in repositories if isinstance(value, str) and value]
        elif github_lookup_enabled and isinstance(github_org.get("repositories"), list) and github_handle:
            owns = [
                f"{github_handle}/{repo_name}"
                for repo_name in github_org["repositories"]
                if isinstance(repo_name, str) and repo_name
            ]

        # Build the alias set from the ROR record + the original search
        # query. The lookup phase in `membership_agent` indexes orgs by
        # `aliases` so any text we feed here becomes a valid resolution key.
        # Without this, an ORCID-derived employment at "Aalto-yliopisto"
        # resolves to ROR "Aalto University" but the membership agent can
        # only see the canonical name and emits "Unresolved membership
        # organization mapping" — losing the affiliation.
        ror_aliases: list[str] = []
        ror_acronyms: list[str] = []
        ror_labels: list[Any] = []
        if isinstance(ror_record, dict):
            raw_aliases = ror_record.get("aliases")
            if isinstance(raw_aliases, list):
                ror_aliases = [v for v in raw_aliases if isinstance(v, str) and v]
            raw_acronyms = ror_record.get("acronyms")
            if isinstance(raw_acronyms, list):
                ror_acronyms = [v for v in raw_acronyms if isinstance(v, str) and v]
            raw_labels = ror_record.get("labels")
            if isinstance(raw_labels, list):
                ror_labels = [v for v in raw_labels if v]

        # Always add the original search-string as an alias when the
        # canonical name differs — preserves the upstream label that was
        # used to find this org.
        merged_aliases: list[str] = list(ror_aliases)
        if isinstance(org_name, str) and org_name and org_name != resolved_name:
            if org_name not in merged_aliases:
                merged_aliases.append(org_name)

        payload = {
            **map_fields(
                "agent.organization",
                {
                    "id": resolved_id,
                    "identifiers_pulse_ror": ror_id
                    if isinstance(ror_id, str)
                    else None,
                    "identifiers_pulse_infoscienceOrganizationIdentifier": infoscience_id
                    if isinstance(infoscience_id, str)
                    else None,
                    "identifiers_pulse_githubOrganizationHandle": github_handle_url,
                    "identifiers_uuid": uuid_value,
                    "idSource": id_source,
                    "name": resolved_name,
                    "identifier": ror_id if isinstance(ror_id, str) else None,
                    "githubOrganizationHandle": github_handle_url,
                    "infoscienceOrganizationIdentifier": infoscience_id
                    if isinstance(infoscience_id, str)
                    else None,
                    "OrganizationType": organization_type,
                    "hasUnit": has_units,
                    "unitOf": [parent_org]
                    if isinstance(parent_org, str) and parent_org
                    else [],
                    "owns": owns,
                    "aliases": merged_aliases,
                    "acronyms": ror_acronyms,
                    "labels": ror_labels,
                    "profile_readme": org_profile_readme,
                },
            ),
            **map_fields(
                "github.organization",
                github_org if isinstance(github_org, dict) else {},
            ),
            **map_fields(
                "ror.organization", ror_record if isinstance(ror_record, dict) else {},
            ),
            **map_fields(
                "infoscience.organization",
                infoscience_match if isinstance(infoscience_match, dict) else {},
            ),
        }
        # No registry record, no stated type: leave the kind unknown.
        if payload.get("pulse:OrganizationType") is None:
            payload.pop("pulse:OrganizationType", None)
        # Internal: the ROR record behind the identity (to repeat the decision
        # later), the parent of a lab's GitHub organization (attached by
        # `infer_github_handle_parents`), and the decision itself.
        if isinstance(ror_record, dict) and ror_record.get("id"):
            payload["_ror_match"] = ror_record_snapshot(ror_record)
        # The unit's own name travels with its Infoscience identity, so the
        # organization keeps it through merges (`identity_rules`).
        if isinstance(infoscience_match, dict) and isinstance(infoscience_match.get("name"), str):
            payload["_infoscience_name"] = infoscience_match["name"].strip()
        if ror_parent_candidate:
            payload["_ror_parent_candidate"] = ror_parent_candidate
        if github_ror_relation:
            payload["_github_ror_relation"] = github_ror_relation

        overrides = context.get("agent_overrides")
        if isinstance(overrides, dict):
            payload.update(overrides)

        raw_output = deepcopy(payload)
        validated_payload, validation_warnings = validate_permissive(
            payload,
            schema_name="organization",
        )
        warnings.extend(validation_warnings)

        derivation_stats = {
            "organization_id": validated_payload.get("id"),
            "organization_name": validated_payload.get("schema:name"),
            "github_lookup_enabled": github_lookup_enabled,
            "source_repositories": (
                deepcopy(source_repositories)
                if isinstance(source_repositories, list)
                else []
            ),
            "owned_repositories": deepcopy(owns),
            "parent_organization": parent_org,
            "unit_ids": deepcopy(has_units),
            "ror_types": deepcopy(ror_types),
        }

        return AgentResult(
            data=validated_payload,
            warnings=warnings,
            raw_output=raw_output,
            stats={"derivation": derivation_stats, "unavailable_providers": unavailable_providers},
        )
