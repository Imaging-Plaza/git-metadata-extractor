"""Turn the papers a repository declares into articles, with their citation counts.

A repository names the paper(s) it asks to be cited for (CITATION.cff
preferred-citation, CITATION.bib, a README "How to cite" section), and
`output_assembly._promote_project_citations` writes them to
`pulse:describedBy` as bare DOI or arXiv IRIs. This stage reads each one's
OpenAlex work record (`providers.openalex`) and:

- **enriches** the article when the graph already has it (same DOI, case
  ignored): its OpenAlex record and citation counts are added, and its
  authors and name are left as they are;
- otherwise **creates** it: name, DOI, authors and the OpenAlex record.

Either way the article gets its citation count (`pulse:hasCitationCount`):
how many works cite it as OpenAlex reported it, the date OpenAlex reported it
(`pulse:citationCountDate`: when the record was read, which a cache hit does
not change), and one count per publication year of the citing works. A count
is a reading on a date, like a repository's stars, so the unifier keeps the
latest (`merge.yaml` `recency_properties`).

**One work, one article.** Two declared IRIs OpenAlex resolves to one work
(a preprint OpenAlex merged into its journal version) become one article, and
the repository's links point at it. A preprint and a journal version OpenAlex
keeps apart stay two articles, each with its own count.

**Authors.** At most `V2_DESCRIBED_BY_MAX_AUTHORS` (default 25), in the
order OpenAlex lists them. An author with an ORCID iD is that ORCID person,
matched against the graph. One without is known by their OpenAlex author id,
which the projections turn into an OpenAlex profile, so PersonShape's
"ORCID or a profile" rule holds and the IRI is the same in every run.

**What it writes on the flat article** (read by both projections): inline
descriptions that the projections mint as nodes, `pulse:hasDeposit` (the
OpenAlex record, a `pulse:Deposit`) and `pulse:hasCitationCount` (a
`pulse:CitationCount` with its count, its date and a
`pulse:hasYearlyCitationCount` list, one `pulse:YearlyCitationCount` per
year). Public keys, because the canonical projection reads the public payload
and never sees `_` fields.

**Fails open.** When OpenAlex cannot be read, the repository keeps its bare
`describedBy` IRIs and the run records a warning. A DOI OpenAlex does not know
stays a bare IRI too: the ontology's `describedBy` takes any IRI.
"""

from __future__ import annotations

import asyncio
import os
import re
from copy import deepcopy
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from git_metadata_extractor.canonicalization.doi import doi_iri
from git_metadata_extractor.observation.evidence import observe_provider
from git_metadata_extractor.pipeline.stages.models import AssembledOutput
from git_metadata_extractor.providers import sources_service
from git_metadata_extractor.providers.openalex import OpenAlexWorks, doi_of

if TYPE_CHECKING:
    from git_metadata_extractor.providers.cache import ProviderCache

REPOSITORY_TYPE = "schema:SoftwareSourceCode"
ARTICLE_TYPE = "schema:ScholarlyArticle"
PERSON_TYPE = "schema:Person"
OPENALEX_PLATFORM = "pulse:OpenAlex"
#: Flat key for a person's OpenAlex author id (`https://openalex.org/A…`). The
#: projections turn it into an OpenAlex `pulse:PlatformProfile`.
OPENALEX_AUTHOR_KEY = "pulse:openalexAuthorIdentifier"
DEFAULT_MAX_AUTHORS = 25
#: Links a repository makes to its papers; both are rewritten to the article.
_PAPER_LINKS = ("pulse:describedBy", "schema:citation")
_ORCID = re.compile(r"(\d{4}-\d{4}-\d{4}-\d{3}[\dX])", re.IGNORECASE)
_OPENALEX_AUTHOR = re.compile(r"^https://openalex\.org/A\d+$")
_SOURCE = "described_by_articles"


def enabled() -> bool:
    """`V2_DESCRIBED_BY_ARTICLES_ENABLED` (default **off**: it calls OpenAlex)."""
    raw = os.getenv("V2_DESCRIBED_BY_ARTICLES_ENABLED", "")
    return raw.strip().lower() in {"1", "true", "t", "yes", "y", "on"}


def max_authors() -> int:
    """`V2_DESCRIBED_BY_MAX_AUTHORS` (default 25): authors kept per new article."""
    raw = os.getenv("V2_DESCRIBED_BY_MAX_AUTHORS", "").strip()
    try:
        value = int(raw) if raw else DEFAULT_MAX_AUTHORS
    except ValueError:
        value = DEFAULT_MAX_AUTHORS
    return max(value, 1)


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _ref(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("@id") or value.get("id")
    return value if isinstance(value, str) and value else None


def _bare_orcid(value: Any) -> str | None:
    match = _ORCID.search(value) if isinstance(value, str) else None
    return match.group(1).upper() if match else None


def declared_dois(assembled: AssembledOutput) -> dict[str, str]:
    """`{declared IRI: DOI}` for every paper a repository declares, in order."""
    found: dict[str, str] = {}
    for entity in _entities(assembled):
        if entity.get("type") != REPOSITORY_TYPE:
            continue
        for value in _as_list(entity.get("pulse:describedBy")):
            iri = _ref(value)
            if iri and iri not in found and (doi := doi_of(iri)):
                found[iri] = doi
    return found


def _entities(assembled: AssembledOutput) -> list[dict[str, Any]]:
    root = assembled.root_entity
    return [
        e
        for e in ([root] if isinstance(root, dict) else []) + assembled.related_entities
        if isinstance(e, dict)
    ]


def _article_index(entities: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Articles by DOI, lowercase: the graph's own spelling may differ."""
    index: dict[str, dict[str, Any]] = {}
    for entity in entities:
        if entity.get("type") != ARTICLE_TYPE:
            continue
        identifiers = entity.get("identifiers")
        candidates = [
            entity.get("id"),
            entity.get("schema:identifier"),
            entity.get("pulse:doi"),
            identifiers.get("schema:identifier")
            if isinstance(identifiers, dict)
            else None,
        ]
        for candidate in candidates:
            if doi := doi_of(_ref(candidate)):
                index.setdefault(doi, entity)
    return index


class _People:
    """The graph's persons, and the authors this stage adds to it."""

    def __init__(self, entities: list[dict[str, Any]]) -> None:
        self.by_id: dict[str, dict[str, Any]] = {}
        self.by_orcid: dict[str, str] = {}
        self.by_openalex: dict[str, str] = {}
        self.added: list[dict[str, Any]] = []
        for entity in entities:
            if entity.get("type") != PERSON_TYPE or not isinstance(
                entity.get("id"),
                str,
            ):
                continue
            self._index(entity)

    def _index(self, person: dict[str, Any]) -> None:
        person_id = person["id"]
        self.by_id[person_id] = person
        identifiers = person.get("identifiers")
        for value in (
            person.get("pulse:orcidIdentifier"),
            identifiers.get("pulse:orcid") if isinstance(identifiers, dict) else None,
            person_id,
        ):
            if orcid := _bare_orcid(value):
                self.by_orcid.setdefault(orcid, person_id)
        openalex = person.get(OPENALEX_AUTHOR_KEY)
        if isinstance(openalex, str):
            self.by_openalex.setdefault(openalex, person_id)
        if _OPENALEX_AUTHOR.match(person_id):
            self.by_openalex.setdefault(person_id, person_id)

    def author(self, author: dict[str, Any], *, work: str) -> str | None:
        """The person id for one OpenAlex authorship, adding a stub if needed."""
        name = author.get("name")
        openalex = (
            author.get("id")
            if _OPENALEX_AUTHOR.match(str(author.get("id") or ""))
            else None
        )
        orcid = _bare_orcid(author.get("orcid"))
        if orcid:
            if known := self.by_orcid.get(orcid):
                return known
            person_id = f"https://orcid.org/{orcid}"
            stub: dict[str, Any] = {
                "id": person_id,
                "type": PERSON_TYPE,
                "shacl": "pulse:PersonShape",
                "identifiers": {"uuid": str(uuid4()), "pulse:orcid": person_id},
                "idSource": "pulse:orcid",
                "schema:name": name,
                "pulse:orcidIdentifier": person_id,
            }
        elif openalex:
            if known := self.by_openalex.get(openalex):
                return known
            person_id = openalex
            # No ORCID iD, GitHub or Infoscience identity: the id resolver has
            # no rung for this person and leaves the OpenAlex id in place.
            stub = {
                "id": person_id,
                "type": PERSON_TYPE,
                "shacl": "pulse:PersonShape",
                "identifiers": {"uuid": str(uuid4())},
                "idSource": OPENALEX_AUTHOR_KEY,
                "schema:name": name,
            }
        else:
            return None
        if openalex:
            stub[OPENALEX_AUTHOR_KEY] = openalex
        stub["_source"] = _SOURCE
        stub["_discovery_reason"] = f"OpenAlex authorship of {work}"
        self.added.append(stub)
        self._index(stub)
        return person_id


def _deposit(work: dict[str, Any]) -> dict[str, Any] | None:
    """The OpenAlex record, described inline for the projections to mint.

    `DepositShape` requires a publication date, so a work without one gets no
    deposit.
    """
    work_id = work.get("id")
    published = work.get("publication_date")
    if not isinstance(work_id, str) or not isinstance(published, str) or not published:
        return None
    deposit = {
        "pulse:platform": OPENALEX_PLATFORM,
        "pulse:platformInternalId": work_id.rsplit("/", maxsplit=1)[-1],
        "schema:datePublished": published,
    }
    if work.get("publisher"):
        deposit["schema:publisher"] = work["publisher"]
    return deposit


def _record_counts(
    article: dict[str, Any],
    work: dict[str, Any],
    fetched_on: str,
) -> None:
    """Add the OpenAlex record and the citation counts to an article."""
    deposit = _deposit(work)
    if deposit is not None:
        kept = [
            d
            for d in _as_list(article.get("pulse:hasDeposit"))
            if not (
                isinstance(d, dict)
                and d.get("pulse:platform") == OPENALEX_PLATFORM
                and d.get("pulse:platformInternalId")
                == deposit["pulse:platformInternalId"]
            )
        ]
        article["pulse:hasDeposit"] = [*kept, deposit]
    count = work.get("cited_by_count")
    # A count is a reading on a date: one without the other is never written.
    if not isinstance(count, int) or not fetched_on:
        return
    article["pulse:hasCitationCount"] = {
        "pulse:citationCount": count,
        "pulse:citationCountDate": fetched_on,
        "pulse:hasYearlyCitationCount": [
            {"pulse:citationYear": item["year"], "pulse:citationCount": item["count"]}
            for item in work.get("counts_by_year") or []
        ],
    }


def _new_article(
    work: dict[str, Any],
    iri: str,
    people: _People,
    *,
    limit: int,
    warnings: list[str],
) -> dict[str, Any] | None:
    """An article for a work the graph does not have, or None if it cannot be one.

    `ArticleShape` needs a name, at least one author and at least one deposit,
    so a work missing any of them stays a bare IRI.
    """
    title = work.get("title")
    if not title or _deposit(work) is None:
        warnings.append(
            f"described_by_articles: kept {iri} as a bare citation "
            "(OpenAlex gives no title or publication date)",
        )
        return None
    authors = [a for a in work.get("authors") or [] if isinstance(a, dict)]
    if len(authors) > limit:
        warnings.append(
            f"described_by_articles: kept the first {limit} of {len(authors)} authors of {iri}",
        )
    refs = list(
        dict.fromkeys(
            ref
            for author in authors[:limit]
            if (ref := people.author(author, work=iri))
        ),
    )
    if not refs:
        warnings.append(
            f"described_by_articles: kept {iri} as a bare citation (OpenAlex names no author)",
        )
        return None
    return {
        "id": iri,
        "type": ARTICLE_TYPE,
        "shacl": "pulse:ArticleShape",
        "identifiers": {"uuid": str(uuid4()), "schema:identifier": iri},
        "idSource": "schema:identifier",
        "schema:name": title,
        "schema:identifier": iri,
        "schema:datePublished": work["publication_date"],
        "schema:author": refs,
        "_source": _SOURCE,
    }


def _rewrite_links(entities: list[dict[str, Any]], replaced: dict[str, str]) -> None:
    for entity in entities:
        if entity.get("type") != REPOSITORY_TYPE:
            continue
        for key in _PAPER_LINKS:
            values = _as_list(entity.get(key))
            if not values:
                continue
            rewritten = [replaced.get(_ref(v) or "", _ref(v) or v) for v in values]
            entity[key] = list(dict.fromkeys(rewritten))


def apply_works(
    assembled: AssembledOutput,
    records: dict[str, dict[str, Any]],
    *,
    limit: int | None = None,
) -> tuple[AssembledOutput, list[str]]:
    """Make articles of the declared papers OpenAlex knows. Pure: no network.

    `records` is `OpenAlexWorks.works_by_doi`'s answer, keyed by DOI.
    """
    limit = max_authors() if limit is None else limit
    root = (
        deepcopy(assembled.root_entity)
        if isinstance(assembled.root_entity, dict)
        else assembled.root_entity
    )
    related = [
        deepcopy(e) if isinstance(e, dict) else e for e in assembled.related_entities
    ]
    out = AssembledOutput(
        root_entity=root,
        related_entities=related,
        excluded_entities=list(assembled.excluded_entities),
        warnings=list(assembled.warnings),
    )
    entities = _entities(out)
    articles = _article_index(entities)
    people = _People(entities)
    warnings: list[str] = []
    replaced: dict[str, str] = {}
    by_work: dict[str, str] = {}
    created: list[dict[str, Any]] = []

    for iri, doi in declared_dois(out).items():
        record = records.get(doi)
        if not isinstance(record, dict):
            continue
        work = record.get("work")
        if not isinstance(work, dict):
            warnings.append(
                f"described_by_articles: OpenAlex has no work for {iri}; kept as a bare citation",
            )
            continue
        work_key = work.get("id") or work.get("doi") or doi
        if work_key in by_work:
            replaced[iri] = by_work[work_key]
            continue
        work_doi = work.get("doi") or doi
        article = articles.get(work_doi) or articles.get(doi)
        if article is None:
            # The repository's own spelling of the DOI when it names this work,
            # so the IRI stays the one earlier runs linked to.
            article_iri = (
                iri
                if doi_of(iri) == work_doi and iri.startswith("https://doi.org/")
                else doi_iri(work_doi)
            )
            article = _new_article(
                work,
                article_iri,
                people,
                limit=limit,
                warnings=warnings,
            )
            if article is None:
                continue
            created.append(article)
            articles[work_doi] = article
        _record_counts(article, work, str(record.get("fetched_on") or ""))
        by_work[work_key] = article["id"]
        replaced[iri] = article["id"]

    out.related_entities.extend([*people.added, *created])
    _rewrite_links(entities, {old: new for old, new in replaced.items() if old != new})
    return out, warnings


async def described_by_articles(
    assembled: AssembledOutput,
    *,
    cache: ProviderCache | None = None,
) -> tuple[AssembledOutput, list[str]]:
    """Read the declared papers from OpenAlex and make articles of them."""
    dois = declared_dois(assembled)
    if not dois:
        return assembled, []
    if sources_service.current_source_mode() == "snapshot":
        sources_service.record_source_gap(
            "snapshot: OpenAlex records for declared papers are unavailable",
        )
        return assembled, []
    client = observe_provider(OpenAlexWorks(cache=cache), "openalex")
    try:
        records = await asyncio.to_thread(
            client.works_by_doi,
            list(dict.fromkeys(dois.values())),
        )
    except Exception as error:  # noqa: BLE001 — network, HTTP status, malformed JSON
        return assembled, [
            (
                f"described_by_articles: OpenAlex could not be read ({error}); "
                "declared papers kept as bare citations"
            ),
        ]
    return apply_works(assembled, records)


__all__ = [
    "OPENALEX_AUTHOR_KEY",
    "apply_works",
    "declared_dois",
    "described_by_articles",
    "enabled",
    "max_authors",
]
