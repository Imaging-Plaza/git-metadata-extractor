"""Conservative identity evidence shared by ROR enrichment and parent selection."""

from __future__ import annotations

import re
import unicodedata
from typing import Any
from urllib.parse import urlsplit

_GENERIC = frozenset(
    """
    foundry research lab labs laboratory laboratories group institute institut institutes
    university college center centre data hub science sciences scientific bio biotech
    biosciences genomics genome genomic cloud platform tech technology technologies systems
    system solutions computational national international corporation corp company
    foundation association network project team engineering medical medicine health
    information intelligence ai machine learning open source global services consulting
    consultants digital software therapeutics pharma pharmaceuticals biology biological
    dynamics analytics consortium initiative department dept division school faculty unit
    office holdings plaza of the and for de la el du des inc ltd gmbh llc co in at an on
    """.split(),  # noqa: SIM905 - keep the vocabulary readable
)

_SHARED_HOSTS = frozenset(
    """
    github.com github.io gitlab.com gitlab.io bitbucket.org readthedocs.io readthedocs.org
    wikipedia.org sites.google.com wordpress.com blogspot.com medium.com notion.site
    gitbook.io netlify.app vercel.app herokuapp.com
    """.split(),  # noqa: SIM905 - keep the vocabulary readable
)

_MIN_TOKEN_LENGTH = 3
_MIN_COMPACT_LENGTH = 4
# A two-letter part of a query is a qualifier too: "GE" in "SDSC-GE", "IT" in
# "ENAC-IT". A record matched through its acronym must account for it.
_MIN_QUALIFIER_LENGTH = 2

# Words that carry no identity when a whole name is compared with a record:
# connectives, the word for "university" or "school" in other languages, and
# legal forms.
_FILLER = frozenset(
    """
    und der die das von les del della van den het och dos das degli
    et di da do zu am im le en
    universite universitat universita universidad universidade ecole hochschule
    laboratoire zentrum istituto instituto
    ag sa se bv nv ab oy plc srl sarl llp spa
    """.split(),  # noqa: SIM905 - keep the vocabulary readable
)


# The kind of organisation a word names, in the languages registry names use:
# "Universität Heidelberg" and "Heidelberg University" name one thing.
_KIND_WORDS = {
    **dict.fromkeys(
        """
        university universitat universite universita universidad universidade
        universiteit uniwersytet univerzita universitet
        """.split(),  # noqa: SIM905 - keep the vocabulary readable
        "university",
    ),
    **dict.fromkeys(["college"], "college"),
    **dict.fromkeys(["school", "ecole", "scuola", "escuela"], "school"),
    **dict.fromkeys(
        ["hospital", "hopital", "ospedale", "klinik", "klinikum", "clinic"], "hospital",
    ),
    **dict.fromkeys(["institute", "institut", "istituto", "instituto"], "institute"),
    **dict.fromkeys(["center", "centre", "centro", "zentrum"], "center"),
    **dict.fromkeys(["laboratory", "laboratoire", "laboratorio"], "laboratory"),
}

# A text that names one of these kinds names an organisation of the matching
# ROR type, or one that carries the kind in its own name: "Universität
# Heidelberg" is not the company "Heidelberg (Poland)".
_KIND_TYPES = {
    "university": frozenset({"education"}),
    "college": frozenset({"education"}),
    "school": frozenset({"education"}),
    "hospital": frozenset({"healthcare"}),
}


def _tokens(value: str) -> set[str]:
    value = re.sub(r"\([^)]*\)", "", value)
    value = re.sub(r"([a-z])([A-Z])", r"\1 \2", value)
    return set(re.findall(r"[^\W\d_]+", value.casefold()))


def _compact(value: str) -> str:
    return "".join(re.findall(r"[^\W\d_]+", value.casefold()))


def _words(value: str) -> set[str]:
    """The words of a text as written: "VirtusLab" is one word, not two."""
    return set(re.findall(r"[^\W\d_]+", re.sub(r"\([^)]*\)", "", value).casefold()))


_COMPOUND = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)+")


def _variant_words(value: str) -> set[str]:
    """The words a record's name is known by.

    A hyphenated compound with a generic part is one word: "Bio-protocol" is
    not "protocol", which would otherwise be all that is left of it.
    """
    value = re.sub(r"\([^)]*\)", "", value)
    words: set[str] = set()
    for compound in _COMPOUND.findall(value):
        parts = compound.casefold().split("-")
        if any(part in _GENERIC for part in parts):
            words.add("".join(parts))
            value = value.replace(compound, " ")
    return words | _tokens(value)


def _query_words(value: str) -> set[str]:
    """The words of a text, and each pair of neighbours written as one.

    "BioRad" and "Bio Rad" both contain "biorad", the one word "Bio-Rad" is
    known by.
    """
    words = _tokens(value)
    ordered = re.findall(
        r"[^\W\d_]+",
        re.sub(r"([a-z])([A-Z])", r"\1 \2", re.sub(r"\([^)]*\)", "", value)).casefold(),
    )
    return words | {first + second for first, second in zip(ordered, ordered[1:], strict=False)}


def organization_name_matches(
    record: dict[str, Any], *names: str | None, allow_generic_exact: bool = False,
) -> bool:
    """Require a whole name/alias/acronym or all distinctive candidate words.

    Evaluate aliases separately: unrelated words from different aliases must
    never combine into identity evidence. A single shared subject word is not
    enough when the candidate has another distinctive word (e.g. Housing).
    """
    queries = [name for name in names if isinstance(name, str) and name.strip()]
    query_tokens = set().union(*(_query_words(name) for name in queries))
    # An acronym is a word of the text, not part of one: "VirtusLab" does not
    # spell VIRTUS.
    written_words = set().union(*(_words(name) for name in queries))
    for acronym in record.get("acronyms") or []:
        if (
            isinstance(acronym, str)
            and len(acronym) >= _MIN_TOKEN_LENGTH
            and acronym.casefold() in written_words
        ):
            return True
    variants = [record.get("name")]
    for key in ("aliases", "labels"):
        variants.extend(record.get(key) or [])
    for item in variants:
        variant = (
            (item.get("label") or item.get("value")) if isinstance(item, dict) else item
        )
        if not isinstance(variant, str):
            continue
        distinctive = {
            word for word in _variant_words(variant) if len(word) >= _MIN_TOKEN_LENGTH
        } - _GENERIC
        if distinctive and distinctive <= query_tokens:
            return True
        compact = _compact(re.sub(r"\([^)]*\)", "", variant))
        if (distinctive or allow_generic_exact) and len(compact) >= _MIN_COMPACT_LENGTH and any(
            compact == _compact(query) for query in queries
        ):
            return True
    return False


def _host(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        host = urlsplit(value if "://" in value else f"https://{value}").hostname
    except ValueError:
        return None
    if not host or "." not in host:
        return None
    host = host.lower().rstrip(".").removeprefix("www.")
    if any(host == shared or host.endswith(f".{shared}") for shared in _SHARED_HOSTS):
        return None
    return host


def organization_website_matches(homepage: Any, record: dict[str, Any]) -> bool | None:
    """True for the same institutional host/subdomain, False for conflict.

    Missing or shared hosting yields no evidence. Compare full hosts, including
    their suffixes: acme.org and acme.com are distinct identities.
    """
    host = _host(homepage)
    candidates = {other for link in record.get("links") or [] if (other := _host(link))}
    if not host or not candidates:
        return None
    return any(host == other or host.endswith(f".{other}") for other in candidates)


def _plain(value: str) -> str:
    """Drop accents so that "Ecole" and "École" compare equal."""
    return "".join(
        char for char in unicodedata.normalize("NFKD", value) if not unicodedata.combining(char)
    )


def _record_names(record: dict[str, Any]) -> list[str]:
    """The record's name, aliases and labels as plain strings."""
    names: list[str] = []
    for item in [record.get("name"), *(record.get("aliases") or []), *(record.get("labels") or [])]:
        value = (item.get("label") or item.get("value")) if isinstance(item, dict) else item
        if isinstance(value, str):
            names.append(value)
    return names


def _record_acronyms(record: dict[str, Any]) -> set[str]:
    return {
        _plain(acronym).casefold()
        for acronym in record.get("acronyms") or []
        if isinstance(acronym, str) and acronym.strip()
    }


def organization_unexplained_words(record: dict[str, Any], query: str) -> set[str]:
    """Distinctive words of ``query`` that none of the record's names contain.

    A record is the organisation a text names only when it accounts for the
    whole text: "Concordia University" is not "Concordia International
    University Estonia", and "BIOP Institute" is not "EPFL - SV - PTECH -
    BIOP", and "SDSC-GE" is not every organisation called SDSC. Words in
    parentheses qualify a name and are ignored.
    """
    words = {
        word for word in _tokens(_plain(query)) if len(word) >= _MIN_QUALIFIER_LENGTH
    } - _GENERIC - _FILLER
    known = _record_acronyms(record)
    for name in _record_names(record):
        known |= _tokens(_plain(name))
    return words - known


def _base_name(value: Any) -> str:
    """The name, compacted, without the qualifier ROR adds to tell namesakes apart.

    Numbers stay: "INRAE 1488" is a unit of INRAE, not another name for it."""
    if not isinstance(value, str):
        return ""
    text = _plain(re.sub(r"\([^)]*\)", "", value)).casefold()
    return "".join(re.findall(r"[^\W_]+", text))


def _name_words(value: str) -> set[str]:
    """Words of a name, with the kind of organisation in one language."""
    words = {_KIND_WORDS.get(word, word) for word in _tokens(_plain(value))}
    return {word for word in words if len(word) >= _MIN_TOKEN_LENGTH and word not in _FILLER}


def organization_shared_words(record: dict[str, Any], query: str) -> int:
    """How many words of the text, as written, one of the record's names has.

    Breaks a tie between namesakes: "Universität Heidelberg" shares two words
    with "Ruprecht-Karls-Universität Heidelberg" and one with the American
    "Heidelberg University". An acronym is one of the names: "MANA" shares its
    one word as much with the institute it abbreviates as with the company
    called Mana, so it settles nothing between them."""
    words = _tokens(_plain(query)) - {"of", "the"}
    acronyms = [acronym for acronym in record.get("acronyms") or [] if isinstance(acronym, str)]
    return max(
        (len(words & _tokens(_plain(name))) for name in [*_record_names(record), *acronyms]),
        default=0,
    )


def _kinds(value: str) -> set[str]:
    return {_KIND_WORDS[word] for word in _tokens(_plain(value)) if word in _KIND_WORDS}


def organization_kind_conflict(record: dict[str, Any], query: str) -> str | None:
    """Why the record cannot be the kind of organisation the text names, if so.

    A university, college, school or hospital named in the text has to be one
    by its ROR type or by its own name."""
    types = {t.casefold() for t in record.get("types") or [] if isinstance(t, str)}
    named = set().union(set(), *(_kinds(name) for name in _record_names(record)))
    for kind in sorted(_kinds(query) & _KIND_TYPES.keys()):
        if not types & _KIND_TYPES[kind] and kind not in named:
            return (
                f"the text names a {kind} and {record.get('name')!r} is none "
                f"(types {sorted(types)})"
            )
    return None


def _qualifier(value: Any) -> set[str]:
    """Words of the parenthesised qualifier ROR gives a national branch."""
    if not isinstance(value, str):
        return set()
    found = re.findall(r"\(([^)]*)\)", value)
    return set().union(set(), *(_tokens(_plain(part)) for part in found))


def namesake_parent(
    record: dict[str, Any], query: str, *, country: str | None = None,
) -> dict[str, Any] | None:
    """The organisation a national branch of the same name belongs to.

    ROR files "BASF (United States)" as a child of "BASF (Germany)". A text
    that names "BASF" or "BASF SE" without the branch's country names the
    organisation, not its branch: the parent is returned unless the text names
    the qualifier or the branch is in ``country`` (a country the context
    already settled)."""
    relationships = record.get("relationships")
    parent = relationships.get("parent") if isinstance(relationships, dict) else None
    if not isinstance(parent, dict) or not isinstance(parent.get("id"), str):
        return None
    own = _base_name(record.get("name"))
    if not own or _base_name(parent.get("name")) != own:
        return None
    qualifier = _qualifier(record.get("name"))
    if qualifier and qualifier <= _tokens(_plain(query)):
        return None
    branch_country = record.get("country")
    if (
        country
        and isinstance(branch_country, dict)
        and branch_country.get("country_code") == country
    ):
        return None
    return parent


def organization_name_distance(record: dict[str, Any], query: str) -> int:
    """How far the query is from the record's closest name.

    0 when the query is one of its names or its acronym (ignoring accents,
    case and a qualifier in parentheses); otherwise 1 plus the number of words
    that differ between the query and the closest name, either way, with the
    record's acronyms accounting for words of the query. "University of
    Washington" is a name of the University of Washington and only close to
    "Washington University". Of the records a query fits, the one at the
    lowest distance is the organisation it names; a tie between different
    records means the query does not settle which one. When the record's
    acronym is all the query has, every holder of that acronym is equally
    close: a short name is no evidence."""
    names = _record_names(record)
    acronyms = _record_acronyms(record)
    wanted = _base_name(query)
    if wanted and (wanted in acronyms or any(_base_name(name) == wanted for name in names)):
        return 0
    query_words = _name_words(query) - acronyms
    if not query_words:
        return 1
    differences = [len(query_words ^ _name_words(name)) for name in names]
    return 1 + min(differences, default=len(query_words))
