"""Whether a repository's own text ties a person's name to their account.

A model asked to name a GitHub account that shows no display name will match
the handle against any author list it is given (`dldou` → "Dongdong Chen").
A name is only evidence for an account when one source entry states both: a
CITATION.cff or AUTHORS entry, or one line of the README, that carries the
name and the login, ORCID iD or e-mail of the account, or a commit the
account authored under that name.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from git_metadata_extractor.canonicalization.github import github_user_iri

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

__all__ = ["context_texts", "git_author_names", "name_tied_to_account", "person_accounts"]

_ORCID = re.compile(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", re.IGNORECASE)
_EMAIL = re.compile(r"[^\s@<>()\"',;]+@[^\s@<>()\"',;]+\.[A-Za-z]{2,}")
_LIST_ITEM = re.compile(r"^(\s*)-(?:\s|$)")
_WORD = re.compile(r"\w+", re.UNICODE)
#: Logins this short also occur as words by chance.
_MIN_LOGIN = 3
_IDENTITY_KEYS = (
    "id",
    "pulse:githubUsername",
    "pulse:orcid",
    "pulse:orcidIdentifier",
    "schema:email",
    "schema:identifier",
)


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            yield from _strings(item)


def person_accounts(person: dict[str, Any]) -> list[str]:
    """The login, ORCID iDs and e-mail addresses a person entity holds."""
    found: list[str] = []
    for key in _IDENTITY_KEYS:
        for text in _strings(person.get(key)):
            iri = github_user_iri(text)
            if iri:
                found.append(iri.rsplit("/", 1)[-1])
            found.extend(m.upper() for m in _ORCID.findall(text))
            found.extend(_EMAIL.findall(text))
    return [a for a in dict.fromkeys(a.casefold() for a in found) if len(a) >= _MIN_LOGIN]


def context_texts(summary: dict[str, Any] | None) -> list[str]:
    """The README excerpt and the attribution files a refiner was shown."""
    if not isinstance(summary, dict):
        return []
    texts = [summary.get("readme_excerpt")]
    aux = summary.get("aux_files")
    if isinstance(aux, dict):
        texts.extend(aux.values())
    return [t for t in texts if isinstance(t, str) and t.strip()]


def git_author_names(contributions: Iterable[dict[str, Any]]) -> dict[str, set[str]]:
    """Commit author names, by the person entity the commits are attributed to."""
    names: dict[str, set[str]] = {}
    for contribution in contributions:
        author = contribution.get("schema:author")
        if isinstance(author, dict):
            author = author.get("id") or author.get("@id")
        name = contribution.get("pulse:gitAuthorName")
        if isinstance(author, str) and isinstance(name, str) and name.strip():
            names.setdefault(author, set()).add(_plain(name))
    return names


def _plain(text: str) -> str:
    return " ".join(_WORD.findall(text.casefold()))


def _entries(text: str) -> Iterator[str]:
    """Each line, and each YAML list item with the lines nested under it."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        yield line
        item = _LIST_ITEM.match(line)
        if not item:
            continue
        depth = len(item[1])
        block = [line]
        for following in lines[index + 1:]:
            if not following.strip() or len(following) - len(following.lstrip()) <= depth:
                break
            block.append(following)
        if len(block) > 1:
            yield "\n".join(block)


def _word(word: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w-]){re.escape(word)}(?![\w-])")


def _states(entry: str, tokens: list[str], accounts: list[str]) -> bool:
    """Whether `entry` holds every word of the name and, besides, an account."""
    rest = entry
    for token in tokens:
        rest, found = _word(token).subn(" ", rest, count=1)
        if not found:
            return False
    return any(_word(account).search(rest) for account in accounts)


def _letters(name: str) -> str:
    return "".join(_WORD.findall(name.casefold()))


def name_tied_to_account(
    name: str,
    accounts: Iterable[str],
    texts: Iterable[str],
    *,
    authored_as: Iterable[str] = (),
    known_as: Iterable[str] = (),
) -> bool:
    """Whether a commit or one source entry states `name` with one of `accounts`.

    The account must appear apart from the name: a login that is one of the
    name's own words is matched by the name, not by a link to it. A name that
    only re-spaces or re-cases a commit author name or a display name the
    account already has (`known_as`: "MaximeSONG" as "Maxime Song") is that
    name."""
    tokens = _WORD.findall(name.casefold())
    if not tokens:
        return False
    accounts = list(accounts)
    letters = "".join(tokens)
    if any(_letters(known) == letters for known in (*authored_as, *known_as)):
        return True
    return any(
        _states(entry, tokens, accounts)
        for text in texts
        for entry in _entries(text.casefold())
    )
