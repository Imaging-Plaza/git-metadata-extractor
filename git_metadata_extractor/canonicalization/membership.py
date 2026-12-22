"""Membership identity: who, where and when, not in what role.

An `org:Membership` links a person to an organization. Its IRI is
``<person>__<org>`` when it carries no dates. A dated membership adds
``__<hash>``, the first eight hex digits of SHA-256 over ``"<start>|<end>"``:
ORCID lists one person's separate positions in one organization (a PhD, later
a postdoc), and each is its own membership.

- The role is not part of the key. Two sources spelling one role differently
  (or one giving a role and the other none) describe one membership, and
  `org:role` holds one value.
- The hash depends on the dates only, so the qualifier survives a change of
  person or organization IRI (a placeholder resolved to ROR, a GitHub account
  IRI lowercased): the membership keeps its suffix.
- A dated and an undated membership of one pair stay two memberships. GitHub
  states only a current affiliation, ORCID dated positions; nothing says the
  undated one is any of the dated ones.

Membership shapes allow at most one start and one end, which the key makes
true by construction.
"""

from __future__ import annotations

import hashlib
from typing import Any

#: Separates the parts of a composite id.
SEPARATOR = "__"


def _date(value: Any) -> str:
    if isinstance(value, list):
        value = next((v for v in value if isinstance(v, str) and v.strip()), "")
    if isinstance(value, dict):
        value = value.get("@value") or value.get("@id") or ""
    return value.strip() if isinstance(value, str) else ""


def membership_dates(membership: dict[str, Any]) -> tuple[str, str]:
    """``(start, end)`` of a membership record, ``""`` where absent."""
    return _date(membership.get("time:hasBeginning")), _date(membership.get("time:hasEnd"))


def membership_qualifier(start: str = "", end: str = "") -> str:
    """``""`` for an undated membership, else ``__<hash(start|end)>``."""
    start, end = _date(start), _date(end)
    if not start and not end:
        return ""
    return SEPARATOR + hashlib.sha256(f"{start}|{end}".encode()).hexdigest()[:8]


def membership_iri(person: str, organization: str, start: str = "", end: str = "") -> str:
    """The IRI of the membership of `person` in `organization` with these dates."""
    return f"{person}{SEPARATOR}{organization}{membership_qualifier(start, end)}"


__all__ = ["SEPARATOR", "membership_dates", "membership_iri", "membership_qualifier"]
