"""Shared GitHub canonical-URL helpers.

Three identifier flavours, all rooted at ``https://github.com/``:

  - user:   ``https://github.com/<username>``
  - org:    ``https://github.com/<handle>`` (same shape as user; the
            User/Organization distinction is in GitHub's `type` field,
            not the URL — so `github_user_iri` and `github_org_iri`
            produce identical IRIs given identical input. The two
            helpers exist for call-site readability.)
  - repo:   ``https://github.com/<owner>/<repo>``

Every helper accepts any reasonable input shape (bare handle, URL,
trailing slash, leading `@`, whitespace) and returns the canonical
URL form (or ``None`` on malformed input). Idempotent on canonical
input.

Identity versus spelling. GitHub logins are case-insensitive: `BIOP` and
`biop` are one account, and the extractor meets both spellings (a repository
URL, a `company` field, a bio mention). The URL helpers above keep the
spelling they are given, because they also build *values* (the handle a
profile shows). An entity's *IRI* comes from `github_account_iri`, which
lowercases the handle, so one account is one node in every repository's
output. Repository IRIs keep GitHub's spelling: the crawler, Neo4j and
GrimoireLab key repositories by that URL.

GitHub handle validation rule (per github.com docs): up to 39 chars,
alphanumeric and hyphens, no leading/trailing hyphen, no consecutive
hyphens. We enforce this via regex in the bare-handle path; URL-form
input is left to schema-level validation downstream (the URL host
already constrains shape).
"""

from __future__ import annotations

import re

_BASE = "https://github.com/"

# GitHub username/org-handle rule: 1-39 chars, alphanumeric or hyphens,
# can't start or end with hyphen, no double hyphens. Lenient: we just
# require alphanumeric + single hyphens, max 39 chars.
_HANDLE_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$")

# Repo name rule: 1-100 chars, alphanumeric, hyphen, underscore, dot.
# Real GitHub also allows other chars but these cover the >99% case.
_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9_.][A-Za-z0-9_.-]{0,99}$")


def _normalise_url_input(value: str) -> str:
    """Strip leading whitespace, the optional `@` prefix many
    profile-style copies carry, and trailing slash."""
    s = value.strip()
    if s.startswith("@"):
        s = s[1:].strip()
    return s.rstrip("/")


def github_user_iri(value: str | None) -> str | None:
    """Canonical GitHub user URL. Accepts bare handle (`caviri`) or
    already-canonical URL. Returns None on malformed input.

    Org and user URLs are identical in shape — see module docstring;
    use `github_org_iri` at the call site if you want to express
    organization intent in the code."""
    if not isinstance(value, str):
        return None
    s = _normalise_url_input(value)
    if not s:
        return None
    if s.lower().startswith(_BASE):
        rest = s[len(_BASE):]
        # Reject anything that looks like a repo (contains `/`).
        if "/" in rest:
            return None
        if not _HANDLE_RE.fullmatch(rest):
            return None
        return _BASE + rest
    # Bare handle.
    if "/" in s:
        return None
    if not _HANDLE_RE.fullmatch(s):
        return None
    return _BASE + s


def github_org_iri(value: str | None) -> str | None:
    """Canonical GitHub org URL. Functionally equivalent to
    `github_user_iri` (same URL shape); separate name for caller-side
    readability."""
    return github_user_iri(value)


def github_account_iri(value: str | None) -> str | None:
    """The identity IRI of a GitHub account (user or organization).

    The canonical URL with the handle lowercased; see the module docstring.
    Use it wherever an entity id is minted from a handle. Returns None on
    malformed input, like `github_user_iri`."""
    canonical = github_user_iri(value)
    return canonical.lower() if canonical else None


#: A GitHub account IRI standing alone or as one endpoint of a composite id
#: (`{person}__{org}`). A handle never contains `_`, so `__` ends it; a `/`
#: after the handle makes it a repository IRI, which keeps its spelling.
_ACCOUNT_IRI_IN_ID_RE = re.compile(
    r"(?:^|(?<=__))https://github\.com/([A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38})(?=$|__)",
)


#: A profile IRI minted for a GitHub account (`urn:pulse:profile:github:Login`,
#: `urn:pulse:org-profile:github:Login`); `profile_iri` lowercases the login.
_PROFILE_IRI_RE = re.compile(r"^(urn:pulse:[a-z-]+:github:)([A-Za-z0-9-]{1,39})$")


def canonical_account_reference(value: str) -> str:
    """`value` with every GitHub account IRI in it made canonical (lowercase).

    Accepts a plain id, a composite one or a GitHub profile IRI; anything else
    comes back unchanged.
    """
    if value.startswith("urn:pulse:"):
        return _PROFILE_IRI_RE.sub(lambda match: match[1] + match[2].lower(), value)
    if "github.com/" not in value:
        return value
    return _ACCOUNT_IRI_IN_ID_RE.sub(lambda match: _BASE + match[1].lower(), value)


def github_repo_iri(value: str | None) -> str | None:
    """Canonical GitHub repository URL. Accepts bare `owner/repo`,
    `@owner/repo`, or already-canonical URL. Returns None on
    malformed input."""
    if not isinstance(value, str):
        return None
    s = _normalise_url_input(value)
    if not s:
        return None
    if s.lower().startswith(_BASE):
        rest = s[len(_BASE):]
    else:
        rest = s
    parts = rest.split("/")
    if len(parts) != 2:
        return None
    owner, repo = parts
    if not _HANDLE_RE.fullmatch(owner):
        return None
    if not _REPO_NAME_RE.fullmatch(repo):
        return None
    return f"{_BASE}{owner}/{repo}"


#: An `@handle` mention in free text: the `@` starts a word (not the middle of
#: an e-mail address or of a URL such as `cdn.jsdelivr.net/npm/simple-icons@3.1.0`)
#: and the handle ends the word (not followed by `.3`, `.com`, `/path` or `@`).
AT_HANDLE_MENTION_RE = re.compile(
    r"(?<![\w.+@/%:=-])@([A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38})(?![\w-]|[./@]\w)",
)


def find_at_handles(text: str | None) -> list[str]:
    """The `@handle`s mentioned in free text, first-seen order, as written.

    Duplicates (case-insensitive) are dropped. Only standalone mentions
    count; see `AT_HANDLE_MENTION_RE`."""
    if not isinstance(text, str) or "@" not in text:
        return []
    handles: list[str] = []
    seen: set[str] = set()
    for match in AT_HANDLE_MENTION_RE.finditer(text):
        handle = match.group(1)
        if handle.casefold() not in seen:
            seen.add(handle.casefold())
            handles.append(handle)
    return handles


# Separators between the handles of a handle-list company string:
# "@a, @b", "@a @b", "@a; @b", "@a / @b", "@a & @b", "@a and @b".
_HANDLE_LIST_SEPARATOR_RE = re.compile(r"(?:[\s,;/|&+]|\band\b)+", re.IGNORECASE)
_AT_HANDLE_TOKEN_RE = re.compile(r"^@([A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38})[.:]?$")


def split_github_handle_list(value: str | None) -> list[str] | None:
    """Split a free-text field made only of GitHub `@handle`s.

    GitHub profile `company` fields often list several organizations by
    handle (``"@TheochemUI, @lab-cosmo, @metatensor"``). Such a string names
    several organizations, not one. Returns the ``@handle`` tokens (first-seen
    order, duplicates removed case-insensitively) when the value holds at
    least two handles and nothing else; ``None`` otherwise — a single handle,
    or any free text next to the handles (``"EPFL - @swisscatplus"``), is left
    to the caller unchanged.
    """
    if not isinstance(value, str) or "@" not in value:
        return None
    tokens = [token for token in _HANDLE_LIST_SEPARATOR_RE.split(value.strip()) if token]
    handles: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        match = _AT_HANDLE_TOKEN_RE.fullmatch(token)
        if match is None:
            return None
        handle = match.group(1)
        if handle.casefold() not in seen:
            seen.add(handle.casefold())
            handles.append(f"@{handle}")
    return handles if len(handles) >= 2 else None  # noqa: PLR2004 - "a list" means two or more


def parse_github_user_iri(iri: str | None) -> str | None:
    """Inverse of `github_user_iri` — return the bare handle, or None."""
    canonical = github_user_iri(iri)
    if canonical is None:
        return None
    return canonical[len(_BASE):]


def parse_github_org_iri(iri: str | None) -> str | None:
    """Alias of `parse_github_user_iri` — same URL shape."""
    return parse_github_user_iri(iri)


def parse_github_repo_iri(iri: str | None) -> tuple[str, str] | None:
    """Inverse — return ``(owner, repo)`` tuple, or None."""
    canonical = github_repo_iri(iri)
    if canonical is None:
        return None
    rest = canonical[len(_BASE):]
    parts = rest.split("/", 1)
    if len(parts) != 2:
        return None
    return parts[0], parts[1]


__all__ = [
    "AT_HANDLE_MENTION_RE",
    "canonical_account_reference",
    "find_at_handles",
    "github_account_iri",
    "github_org_iri",
    "github_repo_iri",
    "github_user_iri",
    "parse_github_org_iri",
    "parse_github_repo_iri",
    "parse_github_user_iri",
    "split_github_handle_list",
]
