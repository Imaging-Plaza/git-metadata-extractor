"""A Person states the articles they wrote, the inverse of `schema:author`.

Over 100 repositories (2026-12-02) every article author was a Person in the
same graph, and no Person carried `pulse:hasAuthoredArticle`.
"""

from __future__ import annotations

from git_metadata_extractor.pipeline.stages.canonical_projection import (
    project_canonical,
)

ALICE = "https://orcid.org/0000-0002-1825-0097"
BOB = "https://github.com/bob"
ARTICLE = "https://doi.org/10.5555/12345678"


def _by_id(graph: dict) -> dict[str, dict]:
    return {node["@id"]: node for node in graph["@graph"]}


def test_each_author_person_links_back_to_the_article() -> None:
    graph = project_canonical(
        [
            {"@id": ALICE, "@type": "schema:Person", "schema:name": "Alice"},
            {
                "@id": BOB,
                "@type": "schema:Person",
                "schema:name": "Bob",
                "pulse:githubUsername": BOB,
            },
            {
                "@id": ARTICLE,
                "@type": "schema:ScholarlyArticle",
                "schema:name": "A paper",
                # Alice twice, and an author who is not in the graph.
                "schema:author": [
                    {"@id": ALICE},
                    ALICE,
                    {"@id": "https://orcid.org/0000-0001-5109-3700"},
                ],
            },
        ],
    )

    nodes = _by_id(graph)
    assert nodes[ALICE]["pulse:hasAuthoredArticle"] == [{"@id": ARTICLE}]
    assert "pulse:hasAuthoredArticle" not in nodes[BOB]
    assert "https://orcid.org/0000-0001-5109-3700" not in nodes
