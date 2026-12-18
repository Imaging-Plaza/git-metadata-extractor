"""Pure DOI normalization owned by the extraction contract.

Kept compatible with the sources service without importing its index library.
"""

from __future__ import annotations

import re

_DOI_PREFIX = "https://doi.org/"
# `https://doi.org/`, `http://dx.doi.org/`, and the scheme-less `doi.org/`
# copies READMEs and model output carry.
_DOI_RESOLVER_PREFIX = re.compile(
    r"(?:https?://)?(?:dx\.)?doi\.org/", re.IGNORECASE | re.ASCII,
)
# `doi:10.…`, `DOI: 10.…`.
_DOI_SCHEME_PREFIX = re.compile(r"doi:\s*", re.IGNORECASE | re.ASCII)


def _strip_doi_prefix(value: str) -> str:
    if resolver := _DOI_RESOLVER_PREFIX.match(value):
        return value[resolver.end():].strip().rstrip("/")
    if scheme := _DOI_SCHEME_PREFIX.match(value):
        return value[scheme.end():].strip().rstrip("/")
    return value


def doi_iri(doi: str | None) -> str | None:
    """Promote a bare or legacy DOI to canonical `https://doi.org/<doi>`.

    Tolerates every reasonable input shape we've seen on the wire:
    bare (`10.5281/zenodo.123`), `doi:`/`DOI: `-prefixed, legacy
    `dx.doi.org` host, `http://`, scheme-less `doi.org/`, trailing slash.
    Idempotent on canonical input. Returns None on empty / whitespace.
    """
    if doi is None:
        return None
    s = str(doi).strip()
    if not s:
        return None
    s = _strip_doi_prefix(s)
    if not s:
        return None
    return _DOI_PREFIX + s


def parse_doi(iri_or_bare: str | None) -> str | None:
    """Inverse of `doi_iri`. Returns the bare `10.…` form, or None."""
    if iri_or_bare is None:
        return None
    s = str(iri_or_bare).strip()
    if not s:
        return None
    return _strip_doi_prefix(s) or None



__all__ = ["doi_iri", "parse_doi"]
