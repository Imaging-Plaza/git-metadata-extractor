"""Identity rules the assembled output must meet, whatever produced it.

Three rules, each decided in one place and enforced here as an invariant of the
output, after every stage that adds or rewrites entities:

- **GitHub account IRIs are lowercase** (`canonicalization.github`). GitHub
  logins are case-insensitive, and one account reached the store as
  `github.com/BIOP` from one repository and `github.com/biop` from another.
  Stages mint account ids with `github_account_iri`; this pass also catches an
  id a model or an older code path spelled otherwise, rewrites the references
  to it, and merges the entities that now share an id. The handle *values*
  (`pulse:githubUsername`, `pulse:githubOrganizationHandle`) keep the
  spelling GitHub reports: they are what a profile shows.

- **A registered organization is named by its registry.** An Infoscience
  unit that is no ROR organization takes the unit's Infoscience name.

- **A ROR organization is named by its ROR record.** Resolvers met the
  organization through search hits whose labels vary (`Meta` from one index,
  `Meta (United States)` from another), so the same ROR id carried different
  names in different repositories. The name is the record's display name
  (`ror.get_organization`, cached), the same for every repository.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from git_metadata_extractor.canonicalization.github import canonical_account_reference
from git_metadata_extractor.pipeline.stages.models import AssembledOutput
from git_metadata_extractor.pipeline.stages.output_assembly import (
    _merge_duplicate_entities,
    _merge_into,
)

#: Keys whose values are observed spellings, not references to an entity.
_VALUE_KEYS = frozenset({
    "pulse:githubUsername",
    "pulse:githubOrganizationHandle",
    "pulse:githubRepositoryHandle",
    "pulse:platformUsername",
    "pulse:organizationHandle",
    "schema:url",
    "schema:sameAs",
    "schema:codeRepository",
    "schema:name",
    "schema:description",
})


def _is_value_key(key: str) -> bool:
    return key in _VALUE_KEYS or key.startswith(("_", "gme-internal:"))


def _canonical_references(value: Any, *, reference: bool) -> Any:
    if isinstance(value, str):
        return canonical_account_reference(value) if reference else value
    if isinstance(value, list):
        return [_canonical_references(item, reference=reference) for item in value]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key == "identifiers" and isinstance(item, dict):
                # Handle values keep their spelling; the composite mirrors the id.
                out[key] = {
                    k: canonical_account_reference(v) if k == "pulse:composite" and isinstance(v, str) else v
                    for k, v in item.items()
                }
            elif _is_value_key(key):
                out[key] = item
            else:
                out[key] = _canonical_references(item, reference=True)
        return out
    return value


def canonicalize_github_accounts(
    assembled: AssembledOutput,
) -> tuple[AssembledOutput, list[str]]:
    """Lowercase every GitHub account IRI used as an id or a reference, and
    merge the entities that come to share an id. ``(assembled, warnings)``."""
    renamed: dict[str, str] = {}

    def canonical(entity: Any) -> Any:
        if not isinstance(entity, dict):
            return entity
        before = entity.get("id")
        after = _canonical_references(entity, reference=True)
        if isinstance(before, str) and after.get("id") != before:
            renamed[before] = after["id"]
        return after

    root = canonical(assembled.root_entity) if assembled.root_entity is not None else None
    related = [canonical(entity) for entity in assembled.related_entities]
    related, merge_warnings = _merge_duplicate_entities(related)
    if isinstance(root, dict) and isinstance(root.get("id"), str):
        same = [e for e in related if isinstance(e, dict) and e.get("id") == root["id"]]
        for entity in same:
            _merge_into(root, entity)
            related.remove(entity)
    warnings = [
        f"identity_rules: GitHub account IRI {old!r} → {new!r} (logins are case-insensitive)"
        for old, new in sorted(renamed.items())
    ]
    warnings.extend(w.replace("output_assembly:", "identity_rules:", 1) for w in merge_warnings)
    return (
        assembled.model_copy(update={"root_entity": root, "related_entities": related}),
        warnings,
    )


_ROR_IRI = re.compile(r"^https://ror\.org/([0-9a-z]{9})$")


def _ror_of(entity: dict[str, Any]) -> str | None:
    """The ROR IRI that is the organization's identity, if any."""
    identifiers = entity.get("identifiers")
    for value in (
        entity.get("id"),
        entity.get("pulse:ror"),
        identifiers.get("pulse:ror") if isinstance(identifiers, dict) else None,
    ):
        for candidate in value if isinstance(value, list) else [value]:
            if isinstance(candidate, dict):
                candidate = candidate.get("@id")  # noqa: PLW2901 - reference form
            if isinstance(candidate, str) and _ROR_IRI.match(candidate.strip().rstrip("/")):
                return candidate.strip().rstrip("/")
    return None


def _is_organization(entity: Any) -> bool:
    if not isinstance(entity, dict):
        return False
    declared = entity.get("type") or entity.get("@type")
    types = declared if isinstance(declared, list) else [declared]
    return "org:Organization" in types


async def name_ror_organizations(
    assembled: AssembledOutput,
    *,
    providers: Any,
) -> tuple[AssembledOutput, list[str]]:
    """Give every ROR-identified organization its ROR record's name.

    Without a ROR provider, or when a record cannot be fetched, the name
    stays as it is. ``(assembled, warnings)``."""
    ror_provider = getattr(providers, "ror", None)
    if ror_provider is None or not hasattr(ror_provider, "get_organization"):
        return assembled, []
    entities = [e for e in [assembled.root_entity, *assembled.related_entities] if _is_organization(e)]
    wanted = sorted({ror for e in entities if (ror := _ror_of(e))})
    names: dict[str, str] = {}
    for ror in wanted:
        try:
            record = await asyncio.to_thread(ror_provider.get_organization, ror)
        except Exception:  # noqa: BLE001 - one organization's name, not the pass
            continue
        name = record.get("name") if isinstance(record, dict) else None
        record_id = str(record.get("id") or "").rstrip("/") if isinstance(record, dict) else ""
        if record_id and not record_id.endswith(ror.rsplit("/", 1)[-1]):
            continue
        if isinstance(name, str) and name.strip() and not name.startswith(("http://", "https://")):
            names[ror] = name.strip()
    warnings: list[str] = []
    for entity in entities:
        ror = _ror_of(entity)
        name = names.get(ror) if ror else None
        if name is None or entity.get("schema:name") == name:
            continue
        previous = entity.get("schema:name")
        if isinstance(previous, str) and previous.strip():
            entity.setdefault("_original_name", previous)
        entity["schema:name"] = name
        warnings.append(
            f"identity_rules: named {ror} from its ROR record: {name!r} (was {previous!r})",
        )
    return assembled, warnings


_INFOSCIENCE_UNIT = re.compile(r"^https://infoscience\.epfl\.ch/entities/orgunit/[0-9a-f-]{36}$")


def name_infoscience_units(assembled: AssembledOutput) -> tuple[AssembledOutput, list[str]]:
    """Give every organization that is an Infoscience unit, and no ROR
    organization, the unit's own name.

    A GitHub organization that turns out to be an Infoscience unit came with
    its GitHub display name ("VITA lab at EPFL"); the unit's name is the one
    Infoscience gives, which the agents carry as ``_infoscience_name``.
    ``(assembled, warnings)``."""
    warnings: list[str] = []
    for entity in [assembled.root_entity, *assembled.related_entities]:
        if not _is_organization(entity) or _ror_of(entity):
            continue
        unit = str(entity.get("id") or "")
        name = entity.get("_infoscience_name")
        if (
            not _INFOSCIENCE_UNIT.match(unit)
            or not isinstance(name, str)
            or not name.strip()
            or entity.get("schema:name") == name.strip()
        ):
            continue
        previous = entity.get("schema:name")
        if isinstance(previous, str) and previous.strip():
            entity.setdefault("_original_name", previous)
        entity["schema:name"] = name.strip()
        warnings.append(
            f"identity_rules: named {unit} from Infoscience: {name.strip()!r} (was {previous!r})",
        )
    return assembled, warnings


__all__ = ["canonicalize_github_accounts", "name_infoscience_units", "name_ror_organizations"]
