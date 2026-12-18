"""No Membership in an organization typed ``pulse:SoftwareProject``.

A software project (metatensor, MDAnalysis, Open Journals, ...) is something
people contribute to, not an institution people hold a position in, so an
``org:Membership`` in one says something the evidence does not. Such
memberships come from GitHub organization membership or a bio, before any
refiner has typed the organization, so they cannot be refused when they are
made. Two places drop them instead:

- `drop_reconciled_software_project_memberships` at the end of the
  reconciled chain, after every producer and refiner: the memberships never
  reach strict validation or assembly, and an organization they alone
  referenced is pruned as an orphan later.
- `drop_software_project_memberships`, a guard late in the assembled chain,
  for anything that still points at a software project there.

The organization itself stays; only the membership and the person's
``org:hasMembership`` reference to it go.

Only a GitHub-only organization can be a software project. One with a ROR or
Infoscience identity (an institution, a lab, a core facility) is not, whatever
a model typed it: `is_software_project` ignores the type there, and
`reset_registered_software_project_types` puts back the type it had before.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from git_metadata_extractor.pipeline.stages.models import (
    AssembledOutput,
    ReconciledEntities,
)

SOFTWARE_PROJECT = "pulse:SoftwareProject"
ORGANIZATION_TYPE_FIELDS = ("pulse:OrganizationType", "pulse:organizationType")
MEMBERSHIP_TYPE = "org:Membership"
ORGANIZATION_TYPE = "org:Organization"
HAS_MEMBERSHIP = "org:hasMembership"


def _values(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def _ref(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("@id") or value.get("id")
    return value if isinstance(value, str) and value else None


def _entity_id(entity: dict[str, Any]) -> str | None:
    return _ref(entity.get("id") or entity.get("@id"))


def _types(entity: dict[str, Any]) -> set[str]:
    return {
        t
        for t in _values(entity.get("type") or entity.get("@type"))
        if isinstance(t, str)
    }


#: Where a model-set software-project type remembers the type it replaced.
TYPE_BEFORE_SOFTWARE_PROJECT = "_type_before_software_project"
_REGISTERED_PREFIXES = ("https://ror.org/", "https://infoscience.epfl.ch/")
_REGISTERED_IDENTIFIERS = ("pulse:ror", "pulse:infoscienceOrganizationIdentifier")


def has_registered_identity(organization: Any) -> bool:
    """Whether an organization has a ROR or Infoscience identity, as its IRI
    or as an identifier."""
    if not isinstance(organization, dict):
        return False
    identifiers = organization.get("identifiers")
    identifiers = identifiers if isinstance(identifiers, dict) else {}
    for key in _REGISTERED_IDENTIFIERS:
        for value in (organization.get(key), identifiers.get(key)):
            if any(_ref(item) for item in _values(value)):
                return True
    for key in ("id", "@id", "schema:identifier"):
        for item in _values(organization.get(key)):
            ref = _ref(item)
            if ref is not None and ref.startswith(_REGISTERED_PREFIXES):
                return True
    return False


def typed_software_project(organization: Any) -> bool:
    """Whether an organization carries the ``pulse:SoftwareProject`` type (any case)."""
    if not isinstance(organization, dict):
        return False
    target = SOFTWARE_PROJECT.casefold()
    for field in ORGANIZATION_TYPE_FIELDS:
        for value in _values(organization.get(field)):
            ref = _ref(value)
            if ref is not None and ref.strip().casefold() == target:
                return True
    return False


def is_software_project(organization: Any) -> bool:
    """Whether an organization is a software project: typed
    ``pulse:SoftwareProject`` and GitHub-only (no ROR or Infoscience identity)."""
    return typed_software_project(organization) and not has_registered_identity(organization)


def reset_software_project_type(organization: dict[str, Any], *, where: str) -> str | None:
    """Undo a ``pulse:SoftwareProject`` type on an organization with a ROR or
    Infoscience identity; return a warning, or None when there was nothing to do.

    The type it had before a model set it comes back (none, if it had none).
    """
    if not typed_software_project(organization):
        organization.pop(TYPE_BEFORE_SOFTWARE_PROJECT, None)
        return None
    if not has_registered_identity(organization):
        return None
    previous = organization.pop(TYPE_BEFORE_SOFTWARE_PROJECT, None)
    if isinstance(previous, str) and previous and previous.casefold() != SOFTWARE_PROJECT.casefold():
        organization["pulse:OrganizationType"] = previous
    else:
        previous = None
        organization.pop("pulse:OrganizationType", None)
    organization.pop("pulse:organizationType", None)
    return (
        f"{where}: {_entity_id(organization)} ({organization.get('schema:name')!r}) has a ROR "
        f"or Infoscience identity, so it is not a {SOFTWARE_PROJECT}; "
        + (f"kept its type {previous}" if previous else "left it untyped")
    )


def reset_registered_software_project_types(
    organizations: list[Any], *, where: str,
) -> list[str]:
    """`reset_software_project_type` over a list of organizations."""
    warnings: list[str] = []
    for organization in organizations:
        if isinstance(organization, dict):
            warning = reset_software_project_type(organization, where=where)
            if warning:
                warnings.append(warning)
    return warnings


def _membership_org(membership: dict[str, Any]) -> str | None:
    """The organization a membership is in: ``org:organization``, else the
    right side of its ``<person>__<org>`` composite id."""
    org = _ref(membership.get("org:organization"))
    if org is not None:
        return org
    membership_id = _entity_id(membership)
    if membership_id and "__" in membership_id:
        return membership_id.split("__")[1]
    return None


class _Dropped:
    """Which ``org:hasMembership`` references to remove."""

    def __init__(
        self,
        projects: dict[str, str],
        dropped: set[str],
        kept: set[str],
    ) -> None:
        self.projects = projects
        self.dropped = dropped
        self.kept = kept

    def __contains__(self, ref: Any) -> bool:
        target = _ref(ref)
        if target is None or target in self.kept:
            return False
        if target in self.dropped:
            return True
        # A reference without a membership body: read its composite id.
        return "__" in target and target.split("__")[1] in self.projects


def _filter_has_membership(person: dict[str, Any], drop: _Dropped) -> None:
    refs = person.get(HAS_MEMBERSHIP)
    if refs is None:
        return
    if isinstance(refs, list):
        person[HAS_MEMBERSHIP] = [ref for ref in refs if ref not in drop]
    elif refs in drop:
        person[HAS_MEMBERSHIP] = []


def _warning(where: str, membership_id: str, org_id: str, name: str) -> str:
    return (
        f"{where}: dropped Membership {membership_id!r} — {org_id} ({name!r}) is a "
        f"{SOFTWARE_PROJECT}; people contribute to a software project, they are "
        "not its members"
    )


def _project_names(organizations: list[Any]) -> dict[str, str]:
    """``{id: name}`` of the software projects among ``organizations``."""
    out: dict[str, str] = {}
    for org in organizations:
        if is_software_project(org):
            org_id = _entity_id(org)
            if org_id is not None:
                name = org.get("schema:name")
                out[org_id] = name if isinstance(name, str) else ""
    return out


def drop_reconciled_software_project_memberships(
    reconciled: ReconciledEntities,
) -> list[str]:
    """Drop, in place, every Membership in a software project, after taking
    the type off organizations that cannot be one. Returns warnings."""
    organizations = reconciled.entities.get("organizations") or []
    type_warnings = reset_registered_software_project_types(
        organizations, where="software_project_memberships",
    )
    projects = _project_names(organizations)
    if not projects:
        return type_warnings
    dropped: dict[str, str] = {}

    def keep(membership: Any) -> bool:
        if not isinstance(membership, dict):
            return True
        org_id = _membership_org(membership)
        if org_id not in projects:
            return True
        dropped[_entity_id(membership) or ""] = org_id
        return False

    reconciled.memberships = [m for m in reconciled.memberships if keep(m)]
    bucket = reconciled.entities.get("memberships")
    if isinstance(bucket, list):
        reconciled.entities["memberships"] = [m for m in bucket if keep(m)]
    kept = {
        _entity_id(m) or ""
        for m in [
            *reconciled.memberships,
            *(reconciled.entities.get("memberships") or []),
        ]
        if isinstance(m, dict)
    }
    drop = _Dropped(projects, set(dropped), kept)
    for person in reconciled.entities.get("persons") or []:
        if isinstance(person, dict):
            _filter_has_membership(person, drop)
    return type_warnings + [
        _warning("software_project_memberships", mid, org_id, projects[org_id])
        for mid, org_id in dropped.items()
    ]


def drop_software_project_memberships(
    assembled: AssembledOutput,
) -> tuple[AssembledOutput, list[str]]:
    """Guard: take the software-project type off organizations with a ROR or
    Infoscience identity, then drop any Membership still in a software
    project, and the persons' references to it."""
    root = (
        deepcopy(assembled.root_entity)
        if isinstance(assembled.root_entity, dict)
        else None
    )
    related = [
        deepcopy(e) if isinstance(e, dict) else e for e in assembled.related_entities
    ]
    organizations = [
        e for e in [root, *related] if isinstance(e, dict) and ORGANIZATION_TYPE in _types(e)
    ]
    warnings = reset_registered_software_project_types(
        organizations, where="software_project_memberships_guard",
    )
    projects = _project_names(organizations)
    dropped: dict[str, str] = {}
    kept: list[Any] = []
    for entity in related:
        if isinstance(entity, dict) and MEMBERSHIP_TYPE in _types(entity):
            org_id = _membership_org(entity)
            if org_id in projects:
                dropped[_entity_id(entity) or ""] = org_id
                continue
        kept.append(entity)
    if not dropped and not warnings:
        return assembled, []
    kept_ids = {
        _entity_id(e) or ""
        for e in kept
        if isinstance(e, dict) and MEMBERSHIP_TYPE in _types(e)
    }
    drop = _Dropped(projects, set(dropped), kept_ids)
    for entity in [root, *kept]:
        if isinstance(entity, dict) and dropped:
            _filter_has_membership(entity, drop)
    warnings += [
        _warning("software_project_memberships_guard", mid, org_id, projects[org_id])
        for mid, org_id in dropped.items()
    ]
    return (
        AssembledOutput(
            root_entity=root,
            related_entities=kept,
            excluded_entities=list(assembled.excluded_entities),
            warnings=list(assembled.warnings),
        ),
        warnings,
    )


__all__ = [
    "SOFTWARE_PROJECT",
    "TYPE_BEFORE_SOFTWARE_PROJECT",
    "drop_reconciled_software_project_memberships",
    "drop_software_project_memberships",
    "has_registered_identity",
    "is_software_project",
    "reset_registered_software_project_types",
    "reset_software_project_type",
    "typed_software_project",
]
