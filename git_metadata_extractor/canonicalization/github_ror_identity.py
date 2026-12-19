"""Is a GitHub organisation the ROR organisation it was matched to, or a unit of it?

A GitHub organisation matched to a ROR record is in one of two situations, and
the graph models them differently:

- **same** — the GitHub account *is* the organisation (github.com/epfl is EPFL,
  github.com/SwissDataScienceCenter is the Swiss Data Science Center). The ROR
  organisation owns the account's repositories and the account is its GitHub
  ``pulse:OrganizationProfile``. It is not a unit of itself.
- **unit** — the GitHub account belongs to a lab, team or school of the
  organisation (github.com/epfl-dlab, github.com/sdsc-ordes). The account is
  its own ``org:Organization``, named as GitHub names it, ``org:unitOf`` the ROR
  organisation, and it owns its repositories.

The decision is deterministic and reads names only where they are decisive.
The GitHub account is the organisation when its handle or display name *is* a
name of the record: its name, an alias, a label or an acronym, compared without
case, accents, punctuation, legal forms ("Inc.", "GmbH") or a qualifier in
parentheses, and with CamelCase and hyphenated handles split into words
(``SwissDataScienceCenter`` is "Swiss Data Science Center", ``epfl`` is the
acronym EPFL, ``idiap`` is "Idiap Research Institute" without the words that
only say what kind of organisation it is). A handle or name that contains a
name or acronym of the record *and more* names a part of it (``epfl-dlab``,
``LCSB@EPFL``, "Swiss Data Science Center - ORD"). A website on a subdomain or
in a section of the record's website, or a description that names the record,
also makes a unit; a shared website alone never makes the account the
organisation itself, because the labs of a university share its domain.

When nothing relates the account to the record, the relation is ``unrelated``:
the caller decides whether the match stands at all. Callers that keep a match
they cannot settle treat it as a unit, so that the GitHub account stays the
owner of its repositories: a parent must never own a repository it does not
own on GitHub.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

SAME = "same"
UNIT = "unit"
UNRELATED = "unrelated"

# Words that connect a name and carry no identity.
_FILLER = frozenset(
    """
    the of de du des la le les l d and et und fur for der die das di del della
    van von at an in en
    """.split(),  # noqa: SIM905 - keep the vocabulary readable
)
# Legal forms: "Logitech, Inc." is Logitech.
_LEGAL = frozenset(
    """
    inc incorporated ltd limited llc gmbh ag sa sarl plc pbc corp corporation co
    company bv nv srl spa
    """.split(),  # noqa: SIM905 - keep the vocabulary readable
)
# Words a formal name adds to say what kind of organisation it is: the GitHub
# account of the "Idiap Research Institute" is `idiap`. Removed from the ROR
# side only — on the GitHub side "epfl-lab" is a lab of EPFL, not EPFL.
_KIND = frozenset(
    """
    research institute institut instituto istituto center centre university
    universitat universite universita foundation laboratory laboratories
    """.split(),  # noqa: SIM905 - keep the vocabulary readable
)

# A record's acronym or compacted name embedded in one word of a handle
# (`unigebiochem`) counts only from this length on: shorter strings start too
# many unrelated words.
_MIN_EMBEDDED_LENGTH = 4
# Below this, an acronym inside a longer name is noise ("AI", "IT").
_MIN_CONTAINED_ACRONYM_LENGTH = 3
# A name stripped to its distinctive core must still be this long to be equal
# to a handle on its own.
_MIN_CORE_LENGTH = 4

_SHARED_HOSTS = frozenset(
    """
    github.com github.io gitlab.com gitlab.io bitbucket.org readthedocs.io
    readthedocs.org wikipedia.org sites.google.com wordpress.com blogspot.com
    medium.com notion.site gitbook.io netlify.app vercel.app herokuapp.com
    """.split(),  # noqa: SIM905 - keep the vocabulary readable
)

_PARENTHETICAL = re.compile(r"\([^)]*\)")


class Relation(BaseModel):
    """The relation of a GitHub organisation to a ROR record, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    reason: str


class RorNames(BaseModel):
    """What identifies a ROR record by name and website."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    names: tuple[tuple[str, ...], ...] = ()
    acronyms: frozenset[str] = frozenset()
    hosts: tuple[str, ...] = ()
    label: str = ""
    #: Words of the record's country, to recognise it in a GitHub location.
    country: tuple[str, ...] = ()


def _plain(value: str) -> str:
    return "".join(
        char
        for char in unicodedata.normalize("NFKD", value)
        if not unicodedata.combining(char)
    )


def words(value: Any, *, drop_parenthetical: bool = True) -> tuple[str, ...]:
    """Lower-case words of a name or handle: CamelCase, hyphens, `@` and
    punctuation split; accents, connectives and legal forms dropped."""
    if not isinstance(value, str):
        return ()
    if drop_parenthetical:
        value = _PARENTHETICAL.sub(" ", value)
    value = _plain(value)
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    value = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", value)
    return tuple(
        word
        for word in re.findall(r"[a-z0-9]+", value.casefold())
        if word not in _FILLER and word not in _LEGAL
    )


def _compact(value: tuple[str, ...]) -> str:
    return "".join(value)


def _host_and_path(value: Any) -> tuple[str | None, str]:
    if not isinstance(value, str) or not value.strip():
        return None, ""
    text = value.strip()
    try:
        parts = urlsplit(text if "://" in text else f"https://{text}")
        host = parts.hostname
    except ValueError:
        return None, ""
    if not host or "." not in host:
        return None, ""
    host = host.lower().rstrip(".").removeprefix("www.")
    if any(host == shared or host.endswith(f".{shared}") for shared in _SHARED_HOSTS):
        return None, ""
    return host, parts.path.strip("/")


def _name_values(values: Any) -> list[str]:
    out: list[str] = []
    for item in values if isinstance(values, list) else [values]:
        value = (
            (item.get("label") or item.get("value"))
            if isinstance(item, Mapping)
            else item
        )
        if isinstance(value, str) and value.strip():
            out.append(value)
    return out


def ror_names(
    *,
    names: Iterable[Any] = (),
    acronyms: Iterable[Any] = (),
    links: Iterable[Any] = (),
    exclude: Iterable[Any] = (),
    country: Any = None,
) -> RorNames:
    """Build the comparison form of a record's names.

    ``exclude`` drops names (not acronyms) equal to one of its values: an
    organisation entity lists the text it was searched with among its aliases,
    and that text (a GitHub handle or display name) is not a name the registry
    gave the organisation.
    """
    excluded = {_compact(words(value)) for value in exclude if isinstance(value, str)}
    excluded.discard("")
    name_words: list[tuple[str, ...]] = []
    acronym_set: set[str] = set()
    label = ""
    for value in _name_values(list(names)):
        tokens = words(value)
        if tokens and _compact(tokens) not in excluded and tokens not in name_words:
            name_words.append(tokens)
            label = label or value
    for value in _name_values(list(acronyms)):
        tokens = words(value)
        if not tokens:
            continue
        # ROR files some full names as acronyms ("Institut de recherche Idiap").
        if len(tokens) > 1:
            if tokens not in name_words:
                name_words.append(tokens)
        else:
            acronym_set.add(tokens[0])
    hosts = []
    for link in links:
        host, _path = _host_and_path(link)
        if host and host not in hosts:
            hosts.append(host)
    return RorNames(
        names=tuple(name_words),
        acronyms=frozenset(acronym_set),
        hosts=tuple(hosts),
        label=label,
        country=words(country),
    )


def ror_names_from_record(
    record: Mapping[str, Any], *, exclude: Iterable[Any] = ()
) -> RorNames:
    """The comparison form of a ROR record as the ROR provider returns it."""
    return ror_names(
        names=[
            record.get("name"),
            *(record.get("aliases") or []),
            *(record.get("labels") or []),
        ],
        acronyms=record.get("acronyms") or [],
        links=record.get("links") or [],
        exclude=exclude,
        country=(record.get("country") or {}).get("country_name")
        if isinstance(record.get("country"), Mapping)
        else None,
    )


def _core(name: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(word for word in name if word not in _KIND)


def _same(form: tuple[str, ...], ror: RorNames, *, acronym_allowed: bool) -> str | None:
    if not form:
        return None
    compact = _compact(form)
    for name in ror.names:
        if form == name or compact == _compact(name):
            return f"equals the ROR name {' '.join(name)!r}"
    if acronym_allowed and compact in ror.acronyms:
        return f"equals the ROR acronym {compact.upper()!r}"
    for name in ror.names:
        core = _core(name)
        if (
            core
            and core != name
            and len(_compact(core)) >= _MIN_CORE_LENGTH
            and (form == core or compact == _compact(core))
        ):
            return f"equals the ROR name {' '.join(name)!r} without the kind of organisation"
    return None


def _contains(form: tuple[str, ...], ror: RorNames) -> str | None:
    """Whether `form` holds a name or acronym of the record plus more."""
    present = set(form)
    if len(present) > 1:
        for name in ror.names:
            distinctive = any(
                len(word) >= _MIN_CONTAINED_ACRONYM_LENGTH for word in name
            )
            extra = [word for word in form if word not in name]
            if distinctive and set(name) <= present and extra:
                return (
                    f"contains the ROR name {' '.join(name)!r} plus {' '.join(extra)!r}"
                )
        for acronym in sorted(ror.acronyms):
            if len(acronym) >= _MIN_CONTAINED_ACRONYM_LENGTH and acronym in present:
                extra = [word for word in form if word != acronym]
                return f"contains the ROR acronym {acronym.upper()!r} plus {' '.join(extra)!r}"
    # A handle without separators: `unigebiochem` holds UNIGE.
    stems = sorted(set(ror.acronyms) | {_compact(name) for name in ror.names})
    for word in form:
        for stem in stems:
            if (
                len(stem) >= _MIN_EMBEDDED_LENGTH
                and len(word) - len(stem) >= 2  # noqa: PLR2004 - a real prefix or suffix
                and (word.startswith(stem) or word.endswith(stem))
            ):
                return (
                    f"word {word!r} contains the ROR name or acronym {stem!r} plus more"
                )
    return None


def _website_relation(website: Any, ror: RorNames) -> tuple[str | None, str]:
    """('unit' | 'shared' | 'conflict' | None, reason) for the GitHub website."""
    host, path = _host_and_path(website)
    if not host or not ror.hosts:
        return None, ""
    for other in ror.hosts:
        if host.endswith(f".{other}"):
            return "unit", f"its website {host} is a subdomain of {other}"
        if host == other and path:
            return "unit", f"its website {host}/{path} is a section of {other}"
    for other in ror.hosts:
        if host == other:
            return "shared", f"it shares the website {host} with the ROR record"
    return "conflict", f"its website {host} is not the ROR website"


def _description_names(description: Any, ror: RorNames) -> str | None:
    tokens = words(description, drop_parenthetical=False)
    if not tokens:
        return None
    text = f" {' '.join(tokens)} "
    for name in ror.names:
        if (
            len(_compact(name)) >= _MIN_EMBEDDED_LENGTH
            and f" {' '.join(name)} " in text
        ):
            return f"its description names {' '.join(name)!r}"
    for acronym in sorted(ror.acronyms):
        if len(acronym) >= _MIN_CONTAINED_ACRONYM_LENGTH and f" {acronym} " in text:
            return f"its description names {acronym.upper()!r}"
    return None


def _in_country(location: Any, ror: RorNames) -> bool:
    """Whether a GitHub location names the record's country."""
    if not ror.country:
        return False
    place = f" {' '.join(words(location, drop_parenthetical=False))} "
    return f" {' '.join(ror.country)} " in place


def acronym_supported(
    ror: RorNames, *, website_kind: str | None, description: Any, location: Any,
) -> bool:
    """Whether something besides the acronym ties the account to the record.

    Many organisations share an acronym: "LINE" is a Japanese company on
    GitHub and a French laboratory in ROR. A shared website, a description
    that spells out the record's name, or a location in the record's country
    is the second signal an acronym needs. A website that is not the record's
    outweighs the description and the location."""
    if website_kind == "conflict":
        return False
    if website_kind in {"unit", "shared"}:
        return True
    text = f" {' '.join(words(description, drop_parenthetical=False))} "
    if any(
        len(_compact(name)) >= _MIN_EMBEDDED_LENGTH and f" {' '.join(name)} " in text
        for name in ror.names
    ):
        return True
    return _in_country(location, ror)


def classify_github_organization(  # noqa: PLR0911, PLR0913 - one return per relation, one keyword per field
    *,
    handle: Any,
    ror: RorNames,
    display_name: Any = None,
    description: Any = None,
    website: Any = None,
    location: Any = None,
) -> Relation:
    """Decide whether a GitHub organisation is the ROR organisation or a unit of it."""
    handle_text = handle.strip() if isinstance(handle, str) else ""
    handle_text = handle_text.rstrip("/").rsplit("/", 1)[-1].lstrip("@")
    handle_words = words(handle_text)
    name_words = words(display_name)
    full_name_words = words(display_name, drop_parenthetical=False)
    website_kind, website_reason = _website_relation(website, ror)

    # An acronym is shared by too many organisations to be identity alone: it
    # needs a website, description or location that also points at the record.
    acronym_allowed = acronym_supported(
        ror, website_kind=website_kind, description=description, location=location,
    )
    for label, form in (("display name", name_words), ("handle", handle_words)):
        reason = _same(form, ror, acronym_allowed=acronym_allowed)
        if reason:
            return Relation(kind=SAME, reason=f"GitHub {label} {reason}")
    for label, form in (("display name", name_words), ("handle", handle_words)):
        if not acronym_allowed and _same(form, ror, acronym_allowed=True):
            return Relation(
                kind=UNRELATED,
                reason=f"the GitHub {label} equals only the ROR acronym "
                f"{_compact(form).upper()!r}, and no website, description or location "
                "points at the same organisation",
            )

    for label, form in (
        ("display name", full_name_words),
        ("display name", name_words),
        ("handle", handle_words),
    ):
        reason = _contains(form, ror)
        if reason:
            return Relation(kind=UNIT, reason=f"GitHub {label} {reason}")
    if website_kind == "unit":
        return Relation(kind=UNIT, reason=f"GitHub organisation: {website_reason}")
    reason = _description_names(description, ror)
    if reason:
        return Relation(kind=UNIT, reason=f"GitHub organisation: {reason}")
    if website_kind == "shared":
        return Relation(
            kind=UNIT,
            reason=f"GitHub organisation: {website_reason}, but no name of the record is its name",
        )
    detail = f"; {website_reason}" if website_reason else ""
    return Relation(
        kind=UNRELATED,
        reason="neither the GitHub handle, display name, description nor website relate "
        f"to the ROR record{detail}",
    )


def ror_record_snapshot(record: Mapping[str, Any]) -> dict[str, Any]:
    """The parts of a ROR record later stages need to repeat the decision or
    add the record as a parent: identity, names, websites and types."""
    snapshot: dict[str, Any] = {}
    for key in (
        "id",
        "name",
        "aliases",
        "acronyms",
        "labels",
        "links",
        "types",
        "country",
    ):
        value = record.get(key)
        if value not in (None, "", [], {}):
            snapshot[key] = value
    return snapshot


__all__ = [
    "SAME",
    "UNIT",
    "UNRELATED",
    "Relation",
    "RorNames",
    "classify_github_organization",
    "ror_names",
    "ror_names_from_record",
    "ror_record_snapshot",
    "words",
]
