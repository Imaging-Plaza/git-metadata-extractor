"""`described_by_articles`: a repository's declared papers become articles.

OpenAlex is never called: a fake session answers with work records shaped
like the API's (`/works?filter=doi:…` and `/works/doi:…`), trimmed to the
fields the stage selects.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from functools import partial
from typing import Any

import pytest

from git_metadata_extractor.observation.query_log import QueryLog, query_log_var
from git_metadata_extractor.pipeline.run import ASSEMBLED_CHAIN
from git_metadata_extractor.pipeline.stages import described_by_articles as stage
from git_metadata_extractor.pipeline.stages.canonical_projection import (
    citation_counts,
    project_canonical,
)
from git_metadata_extractor.pipeline.stages.jsonld_build import (
    build_jsonld_output,
    build_projection_input,
)
from git_metadata_extractor.pipeline.stages.models import AssembledOutput
from git_metadata_extractor.pipeline.stages.substrate import build_substrate
from git_metadata_extractor.providers.cache import ProviderCache
from git_metadata_extractor.providers.openalex import (
    OPENALEX_BASE_URL,
    OpenAlexWorks,
    _trim,
    doi_of,
)
from git_metadata_extractor.schema import load_generated_context, load_jsonld_context
from git_metadata_extractor.validation.layers import Layer, validate_layer

REPO = "https://github.com/example/tool"
DOI = "https://doi.org/10.1000/tool-paper"
#: The article's citation count node; its years are `{COUNT}:<year>`.
COUNT = "urn:pulse:citations:10.1000/tool-paper"
ARXIV = "https://arxiv.org/abs/2401.01234v2"
JOURNAL_DOI = "https://doi.org/10.1000/journal-version"
CARBERRY = "https://orcid.org/0000-0002-1825-0097"
INFOSCIENCE = "https://infoscience.epfl.ch/entities/publication/0f6a4a8e-7d0b-4a8f-9a3c-1b2c3d4e5f60"


def _work(  # noqa: PLR0913 — one keyword per varied field
    doi: str,
    work_id: str,
    *,
    title: str = "Tool: a toolkit for example science",
    count: int = 42,
    authors: list[dict[str, Any]] | None = None,
    also: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "id": f"https://openalex.org/{work_id}",
        "doi": doi,
        "display_name": title,
        "publication_date": "2024-03-01",
        "primary_location": {
            "source": {
                "display_name": "Journal of Example Software",
                "host_organization_name": "Example Press",
            },
        },
        "authorships": authors
        if authors is not None
        else [
            {
                "author": {
                    "id": "https://openalex.org/A1",
                    "display_name": "Josiah Carberry",
                    "orcid": CARBERRY,
                },
            },
            {
                "author": {
                    "id": "https://openalex.org/A2",
                    "display_name": "Ada Example",
                    "orcid": None,
                },
            },
        ],
        "cited_by_count": count,
        "counts_by_year": [
            {"year": 2026, "cited_by_count": 21},
            {"year": 2025, "cited_by_count": 17},
        ],
        # Not an API field: other DOIs the single lookup resolves to this work.
        "_also": list(also),
    }


class _Response:
    def __init__(self, status: int, body: Any) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> Any:
        return self._body


class _Session:
    """Answers like OpenAlex: the filter matches primary DOIs only."""

    def __init__(self, works: list[dict[str, Any]], *, status: int = 200) -> None:
        self.works = works
        self.status = status
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> _Response:
        del timeout
        self.calls.append((url, dict(params or {})))
        if self.status != 200:  # noqa: PLR2004
            return _Response(self.status, {})
        path = url.removeprefix(OPENALEX_BASE_URL)
        public = [{k: v for k, v in w.items() if k != "_also"} for w in self.works]
        if path == "/works":
            wanted = set(params["filter"].removeprefix("doi:").split("|"))
            return _Response(
                200,
                {"results": [w for w in public if doi_of(w["doi"]) in wanted]},
            )
        doi = path.removeprefix("/works/doi:")
        for work, raw in zip(public, self.works, strict=True):
            if doi_of(work["doi"]) == doi or doi in raw["_also"]:
                return _Response(200, work)
        return _Response(404, {"error": "not found"})


def _repository(*described: str) -> dict[str, Any]:
    return {
        "id": REPO,
        "type": "schema:SoftwareSourceCode",
        "shacl": "pulse:RepositoryShape",
        "identifiers": {"pulse:githubRepositoryHandle": REPO},
        "idSource": "pulse:githubRepositoryHandle",
        "schema:name": "tool",
        "pulse:githubRepositoryHandle": REPO,
        "schema:author": ["https://github.com/octo"],
        "pulse:describedBy": list(described),
        "schema:citation": list(described),
    }


def _octo() -> dict[str, Any]:
    return {
        "id": "https://github.com/octo",
        "type": "schema:Person",
        "shacl": "pulse:PersonShape",
        "identifiers": {"pulse:githubUsername": "https://github.com/octo"},
        "idSource": "pulse:githubUsername",
        "schema:name": "Octo",
        "pulse:githubUsername": "https://github.com/octo",
    }


def _assembled(
    *described: str,
    extra: list[dict[str, Any]] | None = None,
) -> AssembledOutput:
    return AssembledOutput(
        root_entity=_repository(*described),
        related_entities=[_octo(), *(extra or [])],
    )


def _run(
    monkeypatch: pytest.MonkeyPatch,
    assembled: AssembledOutput,
    session: _Session,
    cache: ProviderCache | None = None,
) -> tuple[AssembledOutput, list[str]]:
    monkeypatch.setattr(stage, "OpenAlexWorks", partial(OpenAlexWorks, session=session))
    return asyncio.run(stage.described_by_articles(assembled, cache=cache))


def _by_type(assembled: AssembledOutput, kind: str) -> list[dict[str, Any]]:
    return [e for e in assembled.related_entities if e.get("type") == kind]


# --------------------------------------------------------------------------
# DOIs
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("iri", "doi"),
    [
        ("https://doi.org/10.1000/Tool-Paper", "10.1000/tool-paper"),
        ("https://arxiv.org/abs/2401.01234v2", "10.48550/arxiv.2401.01234"),
        ("https://arxiv.org/abs/2401.01234", "10.48550/arxiv.2401.01234"),
        ("https://arxiv.org/pdf/2401.01234v1.pdf", "10.48550/arxiv.2401.01234"),
        ("https://github.com/example/tool", None),
        (None, None),
    ],
)
def test_a_declared_iri_names_one_doi(iri: str | None, doi: str | None) -> None:
    assert doi_of(iri) == doi


# --------------------------------------------------------------------------
# the stage
# --------------------------------------------------------------------------


def test_a_declared_doi_becomes_an_article_with_its_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _Session([_work(DOI, "W1")])

    out, warnings = _run(monkeypatch, _assembled(DOI), session)

    assert warnings == []
    [article] = _by_type(out, "schema:ScholarlyArticle")
    assert article["id"] == DOI
    assert article["schema:name"] == "Tool: a toolkit for example science"
    assert _count(article)["pulse:citationCount"] == 42  # noqa: PLR2004
    assert _count(article)["pulse:citationCountDate"]
    assert _count(article)["pulse:hasYearlyCitationCount"] == [
        {"pulse:citationYear": 2025, "pulse:citationCount": 17},
        {"pulse:citationYear": 2026, "pulse:citationCount": 21},
    ]
    assert article["pulse:hasDeposit"] == [
        {
            "pulse:platform": "pulse:OpenAlex",
            "pulse:platformInternalId": "W1",
            "schema:datePublished": "2024-03-01",
            "schema:publisher": "Example Press",
        },
    ]
    # One request for the whole batch, with the fields it uses selected.
    [(url, params)] = session.calls
    assert url == f"{OPENALEX_BASE_URL}/works"
    assert params["filter"] == "doi:10.1000/tool-paper"
    assert "cited_by_count" in params["select"]
    # The repository's own IRI was already the article's.
    assert out.root_entity["pulse:describedBy"] == [DOI]


def test_authors_with_an_orcid_are_orcid_persons_and_others_openalex_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out, _ = _run(monkeypatch, _assembled(DOI), _Session([_work(DOI, "W1")]))

    [article] = _by_type(out, "schema:ScholarlyArticle")
    assert article["schema:author"] == [CARBERRY, "https://openalex.org/A2"]
    persons = {p["id"]: p for p in _by_type(out, "schema:Person")}
    assert persons[CARBERRY]["pulse:orcidIdentifier"] == CARBERRY
    assert (
        persons[CARBERRY]["pulse:openalexAuthorIdentifier"] == "https://openalex.org/A1"
    )
    ada = persons["https://openalex.org/A2"]
    assert ada["schema:name"] == "Ada Example"
    assert "pulse:orcidIdentifier" not in ada


def test_an_author_already_in_the_graph_is_reused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    known = {
        "id": CARBERRY,
        "type": "schema:Person",
        "shacl": "pulse:PersonShape",
        "identifiers": {"pulse:orcid": CARBERRY},
        "idSource": "pulse:orcid",
        "schema:name": "J. Carberry",
        "pulse:orcidIdentifier": CARBERRY,
    }
    out, _ = _run(
        monkeypatch,
        _assembled(DOI, extra=[known]),
        _Session([_work(DOI, "W1")]),
    )

    carberrys = [p for p in _by_type(out, "schema:Person") if p["id"] == CARBERRY]
    assert carberrys == [known]


def test_the_author_list_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("V2_DESCRIBED_BY_MAX_AUTHORS", "3")
    authors = [
        {
            "author": {
                "id": f"https://openalex.org/A{n}",
                "display_name": f"Author {n}",
                "orcid": None,
            },
        }
        for n in range(10)
    ]

    out, warnings = _run(
        monkeypatch,
        _assembled(DOI),
        _Session([_work(DOI, "W1", authors=authors)]),
    )

    [article] = _by_type(out, "schema:ScholarlyArticle")
    assert len(article["schema:author"]) == 3  # noqa: PLR2004
    assert any("first 3 of 10 authors" in w for w in warnings)


def test_an_arxiv_url_merged_into_a_journal_version_points_at_that_article(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The filter matches only primary DOIs, so the arXiv DOI misses and the
    # single lookup follows OpenAlex's merge to the journal version.
    journal = _work(JOURNAL_DOI, "W9", also=("10.48550/arxiv.2401.01234",))
    session = _Session([journal])

    out, _ = _run(monkeypatch, _assembled(ARXIV), session)

    [article] = _by_type(out, "schema:ScholarlyArticle")
    assert article["id"] == JOURNAL_DOI
    assert out.root_entity["pulse:describedBy"] == [JOURNAL_DOI]
    assert out.root_entity["schema:citation"] == [JOURNAL_DOI]
    assert [url.removeprefix(OPENALEX_BASE_URL) for url, _ in session.calls] == [
        "/works",
        "/works/doi:10.48550/arxiv.2401.01234",
    ]


def test_two_declared_papers_that_are_one_work_make_one_article(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work = _work(DOI, "W1", also=("10.48550/arxiv.2401.01234",))

    out, _ = _run(monkeypatch, _assembled(DOI, ARXIV), _Session([work]))

    [article] = _by_type(out, "schema:ScholarlyArticle")
    assert article["id"] == DOI
    assert out.root_entity["pulse:describedBy"] == [DOI]


def test_an_article_already_in_the_graph_is_enriched_not_duplicated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing = {
        "id": "https://doi.org/10.1000/TOOL-PAPER",
        "type": "schema:ScholarlyArticle",
        "shacl": "pulse:ArticleShape",
        "identifiers": {"schema:identifier": "https://doi.org/10.1000/TOOL-PAPER"},
        "idSource": "schema:identifier",
        "schema:name": "Tool (Infoscience title)",
        "schema:identifier": "https://doi.org/10.1000/TOOL-PAPER",
        "schema:datePublished": "2024-02-15",
        "schema:author": ["https://github.com/octo"],
        "pulse:infoscienceArticleIdentifier": INFOSCIENCE,
    }

    out, _ = _run(
        monkeypatch,
        _assembled(DOI, extra=[existing]),
        _Session([_work(DOI, "W1")]),
    )

    [article] = _by_type(out, "schema:ScholarlyArticle")
    assert article["id"] == existing["id"]
    assert article["schema:name"] == "Tool (Infoscience title)"
    assert article["schema:author"] == ["https://github.com/octo"]
    assert _count(article)["pulse:citationCount"] == 42  # noqa: PLR2004
    # No author stubs: the article's authors were left alone.
    assert [p["id"] for p in _by_type(out, "schema:Person")] == [
        "https://github.com/octo",
    ]
    assert out.root_entity["pulse:describedBy"] == [existing["id"]]


def test_a_doi_openalex_does_not_know_stays_a_bare_citation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out, warnings = _run(monkeypatch, _assembled(DOI), _Session([]))

    assert _by_type(out, "schema:ScholarlyArticle") == []
    assert out.root_entity["pulse:describedBy"] == [DOI]
    assert any("has no work" in w for w in warnings)


def test_openalex_failing_leaves_the_graph_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assembled = _assembled(DOI)
    before = deepcopy(assembled)

    out, warnings = _run(
        monkeypatch,
        assembled,
        _Session([_work(DOI, "W1")], status=503),
    )

    assert out == before
    assert any("could not be read" in w for w in warnings)


def test_snapshot_mode_asks_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        stage.sources_service,
        "current_source_mode",
        lambda: "snapshot",
    )
    session = _Session([_work(DOI, "W1")])

    out, warnings = _run(monkeypatch, _assembled(DOI), session)

    assert session.calls == []
    assert _by_type(out, "schema:ScholarlyArticle") == []
    assert warnings == []


# --------------------------------------------------------------------------
# the cache
# --------------------------------------------------------------------------


def test_a_cache_hit_keeps_the_date_the_count_was_read(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    cache = ProviderCache(tmp_path / "cache.sqlite")
    cache.set(
        OpenAlexWorks._key("10.1000/tool-paper"),  # noqa: SLF001
        {"fetched_on": "2026-10-01", "work": _trim(_work(DOI, "W1"))},
    )
    session = _Session([_work(DOI, "W1", count=99)])

    out, _ = _run(monkeypatch, _assembled(DOI), session, cache=cache)

    assert session.calls == []
    [article] = _by_type(out, "schema:ScholarlyArticle")
    assert _count(article)["pulse:citationCountDate"] == "2026-10-01"
    assert _count(article)["pulse:citationCount"] == 42  # noqa: PLR2004


def test_an_expired_entry_is_read_again(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    cache = ProviderCache(tmp_path / "cache.sqlite")
    cache.set(
        OpenAlexWorks._key("10.1000/tool-paper"),  # noqa: SLF001
        {"fetched_on": "2026-01-01", "work": None},
        ttl_seconds=-1,
    )
    session = _Session([_work(DOI, "W1", count=99)])

    out, _ = _run(monkeypatch, _assembled(DOI), session, cache=cache)

    assert len(session.calls) == 1
    [article] = _by_type(out, "schema:ScholarlyArticle")
    assert _count(article)["pulse:citationCount"] == 99  # noqa: PLR2004
    assert _count(article)["pulse:citationCountDate"] != "2026-01-01"
    # And the fresh answer is cached for the next run.
    again = _Session([])
    _run(monkeypatch, _assembled(DOI), again, cache=cache)
    assert again.calls == []


def test_an_unknown_doi_is_cached_too(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    cache = ProviderCache(tmp_path / "cache.sqlite")
    _run(monkeypatch, _assembled(DOI), _Session([]), cache=cache)

    again = _Session([])
    _run(monkeypatch, _assembled(DOI), again, cache=cache)

    assert again.calls == []


# --------------------------------------------------------------------------
# the projections
# --------------------------------------------------------------------------


def _count(article: dict[str, Any]) -> dict[str, Any]:
    """The inline citation count the stage writes on a flat article."""
    return article["pulse:hasCitationCount"]


def _projected(assembled: AssembledOutput) -> tuple[dict[str, Any], dict[str, Any]]:
    public = build_jsonld_output(
        assembled=assembled,
        jsonld_context=load_jsonld_context(),
    )
    canonical = project_canonical(public["@graph"])
    canonical["@context"] = load_generated_context()
    flat = build_projection_input(
        assembled=assembled,
        jsonld_context=load_jsonld_context(),
    )
    substrate = build_substrate(
        flat,
        run_id="cited",
        context=load_generated_context(),
        run_nodes=[{"@id": "urn:pulse:run:cited", "@type": "pulse:ExtractionRun"}],
    )
    return canonical, substrate


def _nodes(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["@id"]: n for n in document["@graph"]}


def test_both_layers_conform_with_a_new_article(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out, _ = _run(monkeypatch, _assembled(DOI), _Session([_work(DOI, "W1")]))

    canonical, substrate = _projected(out)

    nodes = _nodes(canonical)
    article = nodes[DOI]
    assert article["pulse:hasDeposit"] == [{"@id": "urn:pulse:deposit:openalex:W1"}]
    assert article["pulse:hasCitationCount"] == [{"@id": COUNT}]
    count = nodes[COUNT]
    assert count["@type"] == "pulse:CitationCount"
    assert count["pulse:citationCount"] == 42  # noqa: PLR2004
    assert count["pulse:citationCountDate"]
    assert {ref["@id"] for ref in count["pulse:hasYearlyCitationCount"]} == {
        f"{COUNT}:2025",
        f"{COUNT}:2026",
    }
    year_2025 = nodes[f"{COUNT}:2025"]
    assert year_2025["@type"] == "pulse:YearlyCitationCount"
    assert year_2025["pulse:citationCount"] == 17  # noqa: PLR2004
    assert nodes["urn:pulse:deposit:openalex:W1"]["schema:publisher"] == "Example Press"
    ada = nodes["https://openalex.org/A2"]
    [profile] = ada["pulse:hasProfile"]
    assert nodes[profile["@id"]]["pulse:platform"] == "pulse:OpenAlex"
    result = validate_layer(canonical, Layer.CANONICAL)
    assert not result.skipped
    assert result.conforms, result.violations

    graphs = {g["@id"]: _nodes(g) for g in substrate["@graph"]}
    openalex = graphs["urn:pulse:output:cited:openalex"]
    # The count, and the yearly parts it names, sit with the article slice.
    assert {DOI, "urn:pulse:deposit:openalex:W1", COUNT, f"{COUNT}:2025"} <= set(
        openalex,
    )
    result = validate_layer(substrate, Layer.SUBSTRATE, quads=True)
    assert result.conforms, result.violations


@pytest.mark.parametrize(
    "described",
    [
        {"pulse:citationCount": 42},
        {"pulse:citationCountDate": "2026-12-21"},
        {"pulse:citationCount": -1, "pulse:citationCountDate": "2026-12-21"},
    ],
    ids=["count-without-date", "date-without-count", "negative-count"],
)
def test_a_count_is_minted_only_with_its_date(described: dict[str, Any]) -> None:
    """`CitationCountShape` needs the count and its date together."""
    article = {"@id": DOI, "pulse:doi": DOI, "pulse:hasCitationCount": described}

    assert citation_counts(article) == []


def test_an_enriched_infoscience_article_keeps_each_source_in_its_slice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing = {
        "id": DOI,
        "type": "schema:ScholarlyArticle",
        "shacl": "pulse:ArticleShape",
        "identifiers": {"schema:identifier": DOI},
        "idSource": "schema:identifier",
        "schema:name": "Tool",
        "schema:identifier": DOI,
        "schema:datePublished": "2024-02-15",
        "schema:author": ["https://github.com/octo"],
        "pulse:infoscienceArticleIdentifier": INFOSCIENCE,
    }
    out, _ = _run(
        monkeypatch,
        _assembled(DOI, extra=[existing]),
        _Session([_work(DOI, "W1")]),
    )

    canonical, substrate = _projected(out)

    article = _nodes(canonical)[DOI]
    assert {ref["@id"] for ref in article["pulse:hasDeposit"]} == {
        "urn:pulse:deposit:infoscience:0f6a4a8e-7d0b-4a8f-9a3c-1b2c3d4e5f60",
        "urn:pulse:deposit:openalex:W1",
    }
    assert validate_layer(canonical, Layer.CANONICAL).conforms

    graphs = {g["@id"]: _nodes(g) for g in substrate["@graph"]}
    infoscience = graphs["urn:pulse:output:cited:infoscience"]
    openalex = graphs["urn:pulse:output:cited:openalex"]
    # Infoscience said what the article is and where it deposited it.
    assert infoscience[DOI]["schema:name"] == "Tool"
    assert "pulse:hasCitationCount" not in infoscience[DOI]
    assert (
        "urn:pulse:deposit:infoscience:0f6a4a8e-7d0b-4a8f-9a3c-1b2c3d4e5f60"
        in infoscience
    )
    # OpenAlex said how often it is cited, and where it holds its record.
    assert openalex[DOI]["pulse:hasCitationCount"] == [{"@id": COUNT}]
    assert openalex[COUNT]["pulse:citationCount"] == 42  # noqa: PLR2004
    assert openalex[DOI]["pulse:hasDeposit"] == [
        {"@id": "urn:pulse:deposit:openalex:W1"},
    ]
    assert "urn:pulse:deposit:openalex:W1" in openalex
    assert f"{COUNT}:2026" in openalex
    assert validate_layer(substrate, Layer.SUBSTRATE, quads=True).conforms


def test_the_evidence_trace_takes_the_inline_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The runner records every stage's entities in the evidence trace.

    The stage writes the OpenAlex deposit and the citation count as inline
    objects, which the trace's lineage once tried to hash, failing the
    extraction at the next stage.
    """
    from git_metadata_extractor.observation.evidence import activity  # noqa: PLC0415

    log = QueryLog(run_id="cited", extract_full_path=REPO)
    token = query_log_var.set(log)
    try:
        assembled = _assembled(DOI)
        with activity("repository_agent", kind="rule_based"):
            log.evidence.observe([assembled.root_entity, *assembled.related_entities])
        out, _ = _run(monkeypatch, assembled, _Session([_work(DOI, "W1")]))
        with activity("described_by_articles", kind="transformation"):
            log.evidence.observe([out.root_entity, *out.related_entities])
        canonical, _ = _projected(out)
        document = log.evidence.document(canonical["@graph"])
    finally:
        query_log_var.reset(token)

    assert document["@graph"]


# --------------------------------------------------------------------------
# wiring
# --------------------------------------------------------------------------


def test_the_stage_runs_first_fails_open_and_is_off_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = ASSEMBLED_CHAIN[0]
    assert first.name == "described_by_articles"
    assert first.fail_open
    monkeypatch.delenv("V2_DESCRIBED_BY_ARTICLES_ENABLED", raising=False)
    assert not first.applies(None)  # type: ignore[arg-type]
    monkeypatch.setenv("V2_DESCRIBED_BY_ARTICLES_ENABLED", "true")
    assert first.applies(None)  # type: ignore[arg-type]
