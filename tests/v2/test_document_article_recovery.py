"""Explicit project evidence can support articles without live scholarly calls."""

import asyncio

import pytest

from git_metadata_extractor.agents import ArticleAgentV2, ProviderSet
from git_metadata_extractor.parsers.project_citations import project_citations
from git_metadata_extractor.pipeline.stages.canonical_projection import (
    project_canonical,
)
from git_metadata_extractor.pipeline.stages.raw_projection import project_raw
from git_metadata_extractor.pipeline.stages.substrate import group_by_output
from git_metadata_extractor.providers.mock_github import MockGitHubProvider
from git_metadata_extractor.providers.mock_infoscience import MockInfoscienceProvider
from git_metadata_extractor.schema import load_generated_context
from git_metadata_extractor.validation import Layer, validate_layer
from git_metadata_extractor.validation.schema_validation import StrictSchemaValidator

CFF = """title: Tool
type: software
doi: 10.5281/zenodo.1234
preferred-citation:
  type: article
  title: A supported paper
  doi: 10.1234/paper
  url: https://infoscience.epfl.ch/entities/publication/5a33bfbe-e6c5-4c6e-920b-2dd04cfebc75
  date-published: 2020-02-03
  authors:
    - given-names: Pierre
      family-names: Salvy
"""


def _context(citations, persons=None):
    return {
        "detected_type": "repository",
        "full_name": "owner/tool",
        "known_repositories": [{"id": "https://github.com/owner/tool", "_project_citations": citations}],
        "known_persons": persons if persons is not None else [
            {"id": "https://github.com/pierre", "schema:name": "Pierre SALVY"},
        ],
    }


class BrokenInfoscience(MockInfoscienceProvider):
    def search_publications(self, query):
        del query
        message = "offline scholarly provider"
        raise RuntimeError(message)


@pytest.mark.parametrize("provider", [None, BrokenInfoscience()])
def test_cff_article_survives_absent_or_failed_provider(provider):
    citations = project_citations("", {"CITATION.cff": CFF})
    result = asyncio.run(ArticleAgentV2().run(
        _context(citations), ProviderSet(github=MockGitHubProvider(), infoscience=provider),
    ))
    assert len(result.stats["articles"]) == 1
    article = result.data
    assert article["id"] == "https://doi.org/10.1234/paper"
    assert article["schema:datePublished"] == "2020-02-03"
    assert article["schema:author"] == ["https://github.com/pierre"]
    assert article["_citation_source"] == {"repository": "https://github.com/owner/tool", "document": "CITATION.cff"}
    assert article["pulse:infoscienceArticleIdentifier"] == "https://infoscience.epfl.ch/entities/publication/5a33bfbe-e6c5-4c6e-920b-2dd04cfebc75"
    assert not StrictSchemaValidator().validate_batch([("article", article)]).invalid_entities
    if provider:
        assert result.stats["unavailable_providers"] == ["infoscience"]


@pytest.mark.parametrize("date", ["year: 2020", "date-published: '2020-02-31'", ""])
def test_partial_or_invalid_document_date_remains_link_only(date):
    citations = project_citations("", {"CITATION.cff": CFF.replace("date-published: 2020-02-03", date)})
    result = asyncio.run(ArticleAgentV2().run(_context(citations), ProviderSet(github=MockGitHubProvider())))
    assert citations[0]["iri"] == "https://doi.org/10.1234/paper"
    assert result.stats["articles"] == []


@pytest.mark.parametrize("source", ["CITATION.bib", "README"])
def test_bibtex_publication_metadata_reaches_article(source):
    bib = "@article{paper, title={A supported paper}, doi={10.1234/paper}, url={https://infoscience.epfl.ch/entities/publication/5a33bfbe-e6c5-4c6e-920b-2dd04cfebc75}, author={Salvy, Pierre}, date={2020-02-03}}"
    citations = project_citations("## Citation\n\n" + bib if source == "README" else "", {source: bib} if source != "README" else {})
    result = asyncio.run(ArticleAgentV2().run(_context(citations), ProviderSet(github=MockGitHubProvider())))
    assert result.data["schema:name"] == "A supported paper"
    assert result.data["schema:author"] == ["https://github.com/pierre"]


def test_cff_identifier_list_and_explicit_article_root_are_supported():
    root = CFF.split("preferred-citation:\n")[1]
    root = "\n".join(line[2:] for line in root.splitlines())
    root = root.replace("doi: 10.1234/paper", "identifiers:\n  - type: doi\n    value: 10.1234/paper")
    citations = project_citations("", {"CITATION.cff": root})
    result = asyncio.run(ArticleAgentV2().run(_context(citations), ProviderSet(github=MockGitHubProvider())))
    assert result.data["id"] == "https://doi.org/10.1234/paper"


class ETFLInfoscience(MockInfoscienceProvider):
    def search_publications(self, query):
        if query != "10.1038/s41467-019-13818-7":
            return []
        return [{
            "title": "The ETFL formulation allows multi-omics integration in thermodynamics-compliant metabolism and expression models",
            "doi": "10.1038/s41467-019-13818-7",
            "publicationDate": "2020-01-08",
            "authors": ["Salvy, Pierre Guy Rémy", "Hatzimanikatis, Vassily"],
            "infosciencePublicationIdentifier": "5a33bfbe-e6c5-4c6e-920b-2dd04cfebc75",
        }]


def test_etfl_explicit_paper_matches_unique_author_with_additional_given_names():
    # Opening README paragraph and author spellings retained by the benchmark.
    readme = "Paper_: Salvy, P., Hatzimanikatis, V. The ETFL formulation allows multi-omics integration in thermodynamics-compliant metabolism and expression models. Nat Commun 11, 30 (2020) doi:10.1038/s41467-019-13818-7"
    citations = project_citations(readme, {})
    result = asyncio.run(ArticleAgentV2().run(
        _context(citations), ProviderSet(github=MockGitHubProvider(), infoscience=ETFLInfoscience()),
    ))
    assert result.data["id"] == "https://doi.org/10.1038/s41467-019-13818-7"
    assert result.data["schema:author"] == ["https://github.com/pierre"]
    assert "_citation_source" not in result.data


def test_expanded_author_name_does_not_choose_between_distinct_people():
    citations = [{"iri": "https://doi.org/10.1038/s41467-019-13818-7", "source": "README"}]
    people = [
        {"id": "https://github.com/pierre", "schema:name": "Pierre Salvy"},
        {"id": "https://github.com/other", "schema:name": "Pierre Salvy"},
    ]
    result = asyncio.run(ArticleAgentV2().run(
        _context(citations, people), ProviderSet(github=MockGitHubProvider(), infoscience=ETFLInfoscience()),
    ))
    assert result.stats["articles"] == []


def test_document_article_routes_to_github_without_claiming_scholarly_snapshot():
    citations = project_citations("", {"CITATION.cff": CFF})
    result = asyncio.run(ArticleAgentV2().run(_context(citations), ProviderSet(github=MockGitHubProvider())))
    article = result.data
    node = {**article, "@id": article["id"], "@type": article["type"]}
    raw = project_raw([node], run_id="document-test")
    raw_article = next(n for n in raw["@graph"] if n.get("@type") == "schema:ScholarlyArticle")
    assert raw_article["pulse:partOfRun"] == {"@id": "urn:pulse:output:document-test:github"}
    output = next(n for n in raw["@graph"] if n.get("@type") == "pulse:ExtractionOutput")
    assert output["pulse:platform"] == "pulse:GitHub"
    assert "prov:used" not in output
    deposit = next(n for n in raw["@graph"] if n.get("@type") == "pulse:Deposit")
    assert deposit["pulse:platform"] == "pulse:Infoscience"
    node["schema:author"] = [{"@id": "https://github.com/pierre"}]
    canonical = project_canonical([node, {
        "@id": "https://github.com/pierre", "@type": "schema:Person",
        "schema:name": "Pierre SALVY", "pulse:githubUsername": "https://github.com/pierre",
    }])
    canonical_article = next(n for n in canonical["@graph"] if n.get("@type") == "schema:ScholarlyArticle")
    assert canonical_article["pulse:hasDeposit"] == [{"@id": deposit["@id"]}]
    canonical["@context"] = load_generated_context()
    validation = validate_layer(canonical, Layer.CANONICAL)
    assert not validation.skipped
    assert validation.conforms, validation.violations
    # A different scholarly lookup must not hijack the document's deposit.
    raw["@graph"].append({
        "@id": "urn:pulse:output:document-test:infoscience",
        "@type": "pulse:ExtractionOutput", "pulse:platform": "pulse:Infoscience",
    })
    grouped = group_by_output(raw["@graph"], meta_graph="urn:pulse:run:document-test#meta")
    assert deposit in grouped["urn:pulse:output:document-test:github"]


def test_document_without_identified_deposit_remains_a_citation_link():
    citations = project_citations("", {"CITATION.cff": CFF.replace("  url: https://infoscience.epfl.ch/entities/publication/5a33bfbe-e6c5-4c6e-920b-2dd04cfebc75\n", "")})
    result = asyncio.run(ArticleAgentV2().run(_context(citations), ProviderSet(github=MockGitHubProvider())))
    assert citations[0]["iri"] == "https://doi.org/10.1234/paper"
    assert result.stats["articles"] == []
    assert any("no supported scholarly deposit identifier" in warning for warning in result.warnings)


@pytest.mark.parametrize("provider_deposit", [None, "not-a-publication-id", "5a33bfbe-e6c5-4c6e-920b-2dd04cfebc75"])
def test_provider_hit_cannot_discard_complete_cff_deposit(provider_deposit):
    class CitationInfoscience(MockInfoscienceProvider):
        def search_publications(self, query):
            if query != "10.1234/paper":
                return []
            return [{
                "doi": "10.1234/paper", "title": "Provider paper title",
                "publicationDate": "2020-02-03", "authors": ["Pierre Salvy"],
                "infosciencePublicationIdentifier": provider_deposit,
            }]

    citations = project_citations("", {"CITATION.cff": CFF})
    result = asyncio.run(ArticleAgentV2().run(
        _context(citations), ProviderSet(github=MockGitHubProvider(), infoscience=CitationInfoscience()),
    ))
    assert len(result.stats["articles"]) == 1
    article = result.data
    assert article["pulse:infoscienceArticleIdentifier"] == "https://infoscience.epfl.ch/entities/publication/5a33bfbe-e6c5-4c6e-920b-2dd04cfebc75"
    if provider_deposit in {None, "not-a-publication-id"}:
        assert article["schema:name"] == "A supported paper"
        assert article["_citation_source"] == {"repository": "https://github.com/owner/tool", "document": "CITATION.cff"}
    else:
        assert article["schema:name"] == "Provider paper title"
        assert "_citation_source" not in article
    node = {**article, "@id": article["id"], "@type": article["type"], "schema:author": [{"@id": "https://github.com/pierre"}]}
    canonical = project_canonical([node, {
        "@id": "https://github.com/pierre", "@type": "schema:Person",
        "schema:name": "Pierre SALVY", "pulse:githubUsername": "https://github.com/pierre",
    }])
    canonical["@context"] = load_generated_context()
    validation = validate_layer(canonical, Layer.CANONICAL)
    assert not validation.skipped
    assert validation.conforms, validation.violations
