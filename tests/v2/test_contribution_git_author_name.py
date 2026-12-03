"""A contribution states the git author name its commits carry.

Over 100 repositories (2026-12-02) no Contribution carried
`pulse:gitAuthorName`, although the commit pages GME already reads for the
first and latest commit dates hold it. The name comes from the most recent
commit, costs no extra request, and the email beside it is not kept.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from rdflib import RDF, Graph, Literal, Namespace, URIRef

from git_metadata_extractor.agents import ContributionAgentV2, ProviderSet
from git_metadata_extractor.agents.llm.contribution import LLMContributionAgentV2
from git_metadata_extractor.agents.llm.runtime import LLMRuntimeResult
from git_metadata_extractor.pipeline.stages.canonical_projection import (
    project_canonical,
)
from git_metadata_extractor.pipeline.stages.context_gather import (
    _enrich_contributors_with_commit_bookends,
)
from git_metadata_extractor.pipeline.stages.raw_projection import project_raw
from git_metadata_extractor.providers import github_provider
from git_metadata_extractor.providers.mock_github import MockGitHubProvider
from git_metadata_extractor.validation.ontology import ontology_ttl_path
from git_metadata_extractor.validation.schema_validation import StrictSchemaValidator
from git_metadata_extractor.validation.shacl_validation import SHACLValidator

if TYPE_CHECKING:
    import pytest

REPO = "https://github.com/owner/repo"
ALICE = "https://github.com/alice"
COMPOSITE = f"{ALICE}__{REPO}"
GITHUB_COUNT = 3
SCHEMA = Namespace("http://schema.org/")
PULSE = Namespace("https://open-pulse.epfl.ch/ontology#")


class _Response:
    def __init__(self, page: int) -> None:
        self.status_code = 200
        self.headers = {
            "Link": '<https://api.github.com/x?per_page=1&page=3>; rel="last"',
        }
        name = "  Alice Example  " if page == 1 else "alice-old-laptop"
        date = "2024-06-01T00:00:00Z" if page == 1 else "2020-01-01T00:00:00Z"
        self._body = [
            {
                "commit": {
                    "author": {
                        "name": name,
                        "email": "alice@example.org",
                        "date": date,
                    },
                    "committer": {"date": date},
                },
            },
        ]

    def json(self) -> list[dict[str, Any]]:
        return self._body


def test_the_provider_reads_the_name_from_the_latest_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_get(url: str, **kwargs: Any) -> _Response:
        del url
        return _Response(int(kwargs["params"]["page"]))

    monkeypatch.setattr(github_provider.requests, "get", fake_get)

    bookends = github_provider.RealGitHubProvider().get_commit_bookends(
        "owner/repo",
        "alice",
    )

    assert bookends == {
        "first_date": "2020-01-01T00:00:00Z",
        "last_date": "2024-06-01T00:00:00Z",
        "count": 3,
        "author_name": "Alice Example",
    }


class _Bookends:
    def get_commit_bookends(self, full_name: str, login: str) -> dict[str, Any]:
        del full_name
        if login == "alice":
            return {
                "first_date": "2020-01-01T00:00:00Z",
                "last_date": "2024-06-01T00:00:00Z",
                "count": 3,
                "author_name": "Alice Example",
            }
        # A cache entry written before the name was kept.
        return {"first_date": None, "last_date": None, "count": 0}


def test_context_gather_copies_the_name_onto_the_contributor() -> None:
    contributors: list[dict[str, Any]] = [{"login": "alice"}, {"login": "bob"}]

    _enrich_contributors_with_commit_bookends(
        "owner/repo",
        contributors,
        ProviderSet(github=_Bookends()),
    )

    assert contributors[0]["gitAuthorName"] == "Alice Example"
    assert "gitAuthorName" not in contributors[1]


def _context(*, author_name: str | None) -> dict[str, Any]:
    contributor: dict[str, Any] = {
        "login": "alice",
        "contributions": 3,
        "firstContributionDate": "2020-01-01T00:00:00Z",
        "lastContributionDate": "2024-06-01T00:00:00Z",
    }
    if author_name is not None:
        contributor["gitAuthorName"] = author_name
    return {
        "known_persons": [
            {"id": ALICE, "schema:name": "Alice", "pulse:githubUsername": ALICE},
        ],
        "known_repositories": [{"id": REPO, "contributors": [contributor]}],
    }


def _rule_based(context: dict[str, Any]) -> dict[str, Any]:
    result = asyncio.run(
        ContributionAgentV2().run(context, ProviderSet(github=MockGitHubProvider())),
    )
    [contribution] = result.stats["contributions"]
    return contribution


def test_the_rule_based_contribution_carries_the_name() -> None:
    contribution = _rule_based(_context(author_name="Alice Example"))

    assert contribution["pulse:gitAuthorName"] == "Alice Example"
    assert (
        StrictSchemaValidator()
        .validate_batch(
            [("contribution", contribution)],
        )
        .warnings
        == []
    )


def test_no_name_means_no_field() -> None:
    contribution = _rule_based(_context(author_name=None))

    assert "pulse:gitAuthorName" not in contribution


class _Runtime:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    async def run_json_prompt(self, **_: Any) -> LLMRuntimeResult:
        return LLMRuntimeResult(payload=dict(self._payload), model="m", provider="p")


def _llm(*, author_name: str | None) -> dict[str, Any]:
    invented = {
        "id": COMPOSITE,
        "type": "pulse:Contribution",
        "shacl": "pulse:ContributionShape",
        "identifiers": {"pulse:composite": COMPOSITE, "uuid": "x"},
        "idSource": "pulse:composite",
        "pulse:contributionTo": REPO,
        "pulse:contributionCount": 99,
        "pulse:lastContributionDate": "1999-01-01T00:00:00Z",
        "pulse:gitAuthorName": "Invented By The Model",
        "schema:author": ALICE,
    }
    context = _context(author_name=author_name)
    context["target_person"] = context["known_persons"][0]
    context["target_repository"] = context["known_repositories"][0]
    result = asyncio.run(
        LLMContributionAgentV2(llm_runtime=_Runtime(invented)).run(
            context,
            ProviderSet(github=MockGitHubProvider()),
        ),
    )
    return result.data


def test_the_llm_contribution_takes_the_name_from_github_only() -> None:
    assert _llm(author_name="Alice Example")["pulse:gitAuthorName"] == "Alice Example"
    assert "pulse:gitAuthorName" not in _llm(author_name=None)


def test_the_llm_contribution_finds_the_record_of_a_url_handle() -> None:
    """`pulse:githubUsername` holds the profile URL since 3.0.0 and the
    contributor records hold bare logins; before the match parsed the URL,
    the model's count and dates were never replaced by GitHub's."""
    contribution = _llm(author_name=None)

    assert contribution["pulse:contributionCount"] == GITHUB_COUNT
    assert contribution["pulse:firstContributionDate"] == "2020-01-01T00:00:00Z"
    assert contribution["pulse:lastContributionDate"] == "2024-06-01T00:00:00Z"


def test_both_layers_carry_the_name() -> None:
    node = {
        "@id": COMPOSITE,
        "@type": "pulse:Contribution",
        "schema:author": {"@id": ALICE},
        "pulse:contributionTo": {"@id": REPO},
        "pulse:contributionCount": 3,
        "pulse:gitAuthorName": "Alice Example",
    }

    canonical = project_canonical([node])["@graph"]
    raw = [
        entity
        for graph in project_raw([node], run_id="run-1")["@graph"]
        for entity in graph.get("@graph", [graph])
        if entity.get("@type") == "pulse:Contribution"
    ]

    assert [n.get("pulse:gitAuthorName") for n in canonical] == ["Alice Example"]
    assert [n.get("pulse:gitAuthorName") for n in raw] == ["Alice Example"]


def test_the_v2_contribution_shape_accepts_the_name() -> None:
    # The packaged v2.1.2 ContributionShape is closed; without the local
    # extension the field is a violation whenever canonical output is off.
    shapes = Graph().parse(ontology_ttl_path(), format="turtle")
    contribution = URIRef(COMPOSITE)
    data = Graph()
    data.add((URIRef(REPO), RDF.type, SCHEMA.SoftwareSourceCode))
    data.add((URIRef(ALICE), RDF.type, SCHEMA.Person))
    data.add((contribution, RDF.type, PULSE.Contribution))
    data.add((contribution, PULSE.contributionTo, URIRef(REPO)))
    data.add((contribution, SCHEMA.author, URIRef(ALICE)))
    data.add((contribution, PULSE.contributionCount, Literal(GITHUB_COUNT)))
    data.add((contribution, PULSE.gitAuthorName, Literal("Alice Example")))

    result = SHACLValidator().validate_graph(data, shapes)

    assert [v for v in result.violations if v["focusNode"] == COMPOSITE] == []
