"""Pure DOI normalization owned by the extraction contract.

Kept compatible with the sources service without importing its index library.
"""

from __future__ import annotations

import re

_DOI_PREFIX = "https://doi.org/"
_DOI_RESOLVER_PREFIX = re.compile(r"https?://(?:dx\.)?doi\.org/", re.IGNORECASE | re.ASCII)


def doi_iri(doi: str | None) -> str | None:
    """Promote a bare or legacy DOI to canonical `https://doi.org/<doi>`.

    Tolerates every reasonable input shape we've seen on the wire:
    bare (`10.5281/zenodo.123`), `doi:`-prefixed, legacy `dx.doi.org`
    host, trailing slash. Idempotent on canonical input. Returns None
    on empty / whitespace.
    """
    if doi is None:
        return None
    s = str(doi).strip()
    if not s:
        return None
    if resolver := _DOI_RESOLVER_PREFIX.match(s):
        return (_DOI_PREFIX + s[resolver.end() :]).rstrip("/")
    if s.lower().startswith("doi:"):
        s = s[len("doi:") :]
    return _DOI_PREFIX + s


def parse_doi(iri_or_bare: str | None) -> str | None:
    """Inverse of `doi_iri`. Returns the bare `10.…` form, or None."""
    if iri_or_bare is None:
        return None
    s = str(iri_or_bare).strip()
    if not s:
        return None
    if resolver := _DOI_RESOLVER_PREFIX.match(s):
        return s[resolver.end() :].rstrip("/") or None
    if s.lower().startswith("doi:"):
        return s[len("doi:") :].rstrip("/") or None
    return s



__all__ = ["doi_iri", "parse_doi"]
