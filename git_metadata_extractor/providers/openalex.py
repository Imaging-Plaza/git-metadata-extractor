"""OpenAlex work records by DOI, for the papers a repository declares.

A repository names the paper(s) it asks to be cited for (`pulse:describedBy`).
`described_by_articles` turns each into a `schema:ScholarlyArticle` and records
how often it is cited. Both come from one OpenAlex work record: the title,
date and authors, plus `cited_by_count` and `counts_by_year`. So a paper costs
one record read, never a search over the works citing it.

Records are read in batches through the DOI filter, trimmed to what the stage
uses, and cached per DOI for a quarter (`V2_OPENALEX_CACHE_TTL_DAYS`, default
90): counts that are a few weeks old are fine, and a newly declared paper is
still read at once. The cached value keeps the date it was read on, because
that is the date the count is true for. A cache hit does not change it.

A DOI OpenAlex does not know is cached too, for a week, so it is not asked
again on every run but is found soon after OpenAlex adds it.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import requests

from git_metadata_extractor.canonicalization.doi import parse_doi
from git_metadata_extractor.providers.cache import ProviderCache, cache_refresh_active

if TYPE_CHECKING:
    from collections.abc import Iterable

OPENALEX_BASE_URL = "https://api.openalex.org"

#: Fields read from a work. `select` keeps the response small.
_SELECT = (
    "id,doi,display_name,publication_date,primary_location,"
    "authorships,cited_by_count,counts_by_year"
)
#: DOIs per filtered request. OpenAlex accepts up to 100 OR'ed values.
BATCH_SIZE = 50
#: Bump when `_trim` changes, so cached records of the old shape are not read.
_RECORD_SHAPE = 1
SECONDS_PER_DAY = 86_400
DEFAULT_CACHE_TTL_DAYS = 90
#: How long "OpenAlex has no work for this DOI" is believed.
UNKNOWN_DOI_TTL_DAYS = 7
_TIMEOUT_SECONDS = 20
_HTTP_OK = 200
_HTTP_NOT_FOUND = 404

_ARXIV_ABS = re.compile(
    r"^https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/(?P<id>[^?#]+?)(?:v\d+)?(?:\.pdf)?/?$",
    re.IGNORECASE,
)
_DOI = re.compile(r"^10\.\d{4,9}/\S+$")


def doi_of(iri: Any) -> str | None:
    """The bare, lowercase DOI a declared paper IRI names, or None.

    A DOI URL gives its DOI. An arXiv abstract or PDF URL gives the DOI arXiv
    registers for the paper, `10.48550/arXiv.<id>`, without the version: the
    DOI names the paper, not one revision of it. DOIs are case-insensitive, so
    the lowercase form is the key.
    """
    if not isinstance(iri, str) or not iri.strip():
        return None
    value = iri.strip()
    arxiv = _ARXIV_ABS.match(value)
    if arxiv:
        return f"10.48550/arxiv.{arxiv.group('id').lower()}"
    bare = parse_doi(value)
    if bare and _DOI.match(bare):
        return bare.lower()
    return None


def cache_ttl_seconds() -> float:
    """`V2_OPENALEX_CACHE_TTL_DAYS` (default 90) in seconds."""
    raw = os.getenv("V2_OPENALEX_CACHE_TTL_DAYS", "").strip()
    try:
        days = float(raw) if raw else DEFAULT_CACHE_TTL_DAYS
    except ValueError:
        days = DEFAULT_CACHE_TTL_DAYS
    return max(days, 0) * SECONDS_PER_DAY


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _trim(work: dict[str, Any]) -> dict[str, Any]:
    """The parts of a work record `described_by_articles` uses."""
    location = work.get("primary_location") or {}
    source = location.get("source") if isinstance(location, dict) else None
    publisher = (
        source.get("host_organization_name") if isinstance(source, dict) else None
    )
    authors: list[dict[str, Any]] = []
    for authorship in work.get("authorships") or []:
        author = authorship.get("author") if isinstance(authorship, dict) else None
        if not isinstance(author, dict):
            continue
        name = author.get("display_name")
        if not isinstance(name, str) or not name.strip():
            continue
        orcid = author.get("orcid")
        author_id = author.get("id")
        authors.append(
            {
                "id": author_id if isinstance(author_id, str) and author_id else None,
                "name": name.strip(),
                "orcid": orcid if isinstance(orcid, str) and orcid else None,
            },
        )
    by_year = [
        {"year": year, "count": count}
        for item in work.get("counts_by_year") or []
        if isinstance(item, dict)
        and (year := _int(item.get("year"))) is not None
        and (count := _int(item.get("cited_by_count"))) is not None
    ]
    title = work.get("display_name") or work.get("title")
    return {
        "id": work.get("id") if isinstance(work.get("id"), str) else None,
        "doi": doi_of(work.get("doi")),
        "title": title.strip() if isinstance(title, str) and title.strip() else None,
        "publication_date": work.get("publication_date")
        if isinstance(work.get("publication_date"), str)
        else None,
        "publisher": publisher if isinstance(publisher, str) and publisher else None,
        "cited_by_count": _int(work.get("cited_by_count")),
        "counts_by_year": sorted(by_year, key=lambda item: item["year"]),
        "authors": authors,
    }


class OpenAlexWorks:
    """Read OpenAlex work records by DOI, through the provider cache.

    Provider-shaped so `observe_provider(..., "openalex")` records each call
    in the evidence trace, and the run reports how OpenAlex answered.
    """

    def __init__(
        self,
        *,
        cache: ProviderCache | None = None,
        ttl_seconds: float | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self._cache = cache
        self._ttl_seconds = cache_ttl_seconds() if ttl_seconds is None else ttl_seconds
        self._session = session or requests.Session()

    @staticmethod
    def _key(doi: str) -> str:
        return ProviderCache.make_key(
            "openalex",
            "work_by_doi",
            doi=doi,
            shape=_RECORD_SHAPE,
        )

    def _params(self, **extra: Any) -> dict[str, Any]:
        params: dict[str, Any] = {"select": _SELECT, **extra}
        if mailto := os.getenv("OPENALEX_MAILTO", "").strip():
            params["mailto"] = mailto
        if api_key := os.getenv("OPENALEX_API_KEY", "").strip():
            params["api_key"] = api_key
        return params

    def _get(self, path: str, **params: Any) -> dict[str, Any] | None:
        """One request. None for a 404; `LookupError` for any other failure."""
        response = self._session.get(
            f"{OPENALEX_BASE_URL}{path}",
            params=self._params(**params),
            timeout=_TIMEOUT_SECONDS,
        )
        if response.status_code == _HTTP_NOT_FOUND:
            return None
        if response.status_code != _HTTP_OK:
            message = f"OpenAlex returned HTTP {response.status_code} for {path}"
            raise LookupError(message)
        data = response.json()
        if not isinstance(data, dict):
            message = f"OpenAlex returned no JSON object for {path}"
            raise LookupError(message)  # noqa: TRY004 — a failed lookup, not a caller bug
        return data

    def _fetch_batch(self, dois: list[str]) -> dict[str, dict[str, Any]]:
        """Works whose primary DOI is one of `dois`, keyed by that DOI."""
        data = self._get(
            "/works",
            filter="doi:" + "|".join(dois),
            **{"per-page": len(dois)},
        )
        found: dict[str, dict[str, Any]] = {}
        for work in (data or {}).get("results") or []:
            if isinstance(work, dict) and (doi := doi_of(work.get("doi"))):
                found.setdefault(doi, _trim(work))
        return found

    def _fetch_one(self, doi: str) -> dict[str, Any] | None:
        """A DOI the filter missed: the single lookup also follows merged works."""
        data = self._get(f"/works/doi:{doi}")
        return _trim(data) if data else None

    def _store(self, doi: str, record: dict[str, Any]) -> None:
        if self._cache is None:
            return
        ttl = (
            self._ttl_seconds
            if record.get("work")
            else UNKNOWN_DOI_TTL_DAYS * SECONDS_PER_DAY
        )
        self._cache.set(self._key(doi), record, ttl_seconds=min(ttl, self._ttl_seconds))

    def works_by_doi(self, dois: Iterable[str]) -> dict[str, dict[str, Any]]:
        """`{doi: {"fetched_on": "YYYY-MM-DD", "work": <record> | None}}`.

        Every DOI asked gets an entry; `work` is None when OpenAlex has none.
        Raises `LookupError` when OpenAlex cannot be read: nothing is cached
        for the DOIs it did not answer.
        """
        wanted = list(dict.fromkeys(d for d in dois if isinstance(d, str) and d))
        records: dict[str, dict[str, Any]] = {}
        if self._cache is not None and not cache_refresh_active():
            for doi in wanted:
                cached = self._cache.get(self._key(doi))
                if isinstance(cached, dict) and "fetched_on" in cached:
                    records[doi] = cached
        missing = [doi for doi in wanted if doi not in records]
        # A `|` or `,` inside a DOI would split the filter; ask those alone.
        batchable = [doi for doi in missing if not set(doi) & {"|", ","}]
        fetched_on = _today()
        found: dict[str, dict[str, Any]] = {}
        for start in range(0, len(batchable), BATCH_SIZE):
            found.update(self._fetch_batch(batchable[start : start + BATCH_SIZE]))
        for doi in missing:
            work = found.get(doi)
            if work is None:
                work = self._fetch_one(doi)
            record = {"fetched_on": fetched_on, "work": work}
            self._store(doi, record)
            records[doi] = record
        return {doi: records[doi] for doi in wanted}


__all__ = [
    "BATCH_SIZE",
    "DEFAULT_CACHE_TTL_DAYS",
    "OPENALEX_BASE_URL",
    "OpenAlexWorks",
    "cache_ttl_seconds",
    "doi_of",
]
