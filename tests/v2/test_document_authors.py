import asyncio
from pathlib import Path

from git_metadata_extractor.agents import ProviderSet, RepositoryAgentV2
from git_metadata_extractor.pipeline.run import (
    _assemble_output,
    _author_class_validation,
    _build_jsonld,
    _project_canonical,
    _project_substrate,
    _prune_dangling_refs,
    _reconcile_entities,
    _record_extraction_run,
    _strict_validation,
    _write_substrate,
)
from git_metadata_extractor.pipeline.stages.document_authors import (
    recover_document_authors,
)
from git_metadata_extractor.pipeline.stages.raw_projection import project_raw
from git_metadata_extractor.pipeline.state import PipelineState
from git_metadata_extractor.providers.detection.github_url_classifier import (
    classify_github_url,
)
from git_metadata_extractor.providers.mock_github import MockGitHubProvider
from git_metadata_extractor.schema import load_jsonld_context
from git_metadata_extractor.validation import (
    Layer,
    validate_layer,
    validate_substrate,
)


def test_only_documented_authors_with_valid_identity_are_recovered():
    repository = "https://github.com/cran/lme4"
    iri = "https://orcid.org/0000-0001-8316-9503"
    text = (
        f"Author: Douglas Bates [aut] (ORCID: <{iri}>),\n"
        "  Helper Person [ctb] (ORCID: <https://orcid.org/0000-0002-0210-0342>),\n"
        "  Invalid Checksum [aut] (ORCID: <https://orcid.org/0000-0002-0210-0341>),\n"
        "  Name Only [aut]\nMaintainer: Another Person\n"
    )
    repo = {"id": repository}
    buckets = {"repositories": [repo]}
    context = {"full_name": "cran/lme4", "aux_files": {"DESCRIPTION": text}}
    warnings = recover_document_authors(buckets, context)
    assert repo["schema:author"] == [iri]
    assert [p["schema:name"] for p in buckets["persons"]] == ["Douglas Bates"]
    assert warnings
    recover_document_authors(buckets, context)
    assert len(buckets["persons"]) == 1
    assert repo["schema:author"] == [iri]


def test_retained_lme4_credit_reaches_valid_canonical_and_substrate_graphs():
    name = "cran/lme4"
    url = f"https://github.com/{name}"
    repository = {
        "full_name": name,
        "metadata": {
            "full_name": name,
            "name": "lme4",
            "owner": {"login": "cran", "type": "Organization"},
        },
        "aux_files": {
            "DESCRIPTION": (
                Path(__file__).parent / "fixtures/lme4-author.dcf"
            ).read_text(),
        },
    }
    providers = ProviderSet(github=MockGitHubProvider())
    result = asyncio.run(
        RepositoryAgentV2().run(
            {"full_name": name, "repository_context": repository}, providers,
        ),
    )
    state = PipelineState(
        run_id="document-authors",
        classification=classify_github_url(url),
        runtime="rule_based",
        providers=providers,
        jsonld_context=load_jsonld_context(),
        gathered_context={"repository": repository},
        buckets={"repositories": [result.data]},
    )
    _reconcile_entities(state)
    _strict_validation(state)
    assert not state.artifacts.strict_batch.invalid_entities
    _assemble_output(state)
    _author_class_validation(state)
    _prune_dangling_refs(state)
    _build_jsonld(state)
    _project_substrate(state)
    _project_canonical(state)
    _record_extraction_run(state)
    asyncio.run(_write_substrate(state))

    expected = {
        "Douglas Bates",
        "Martin Maechler",
        "Ben Bolker",
        "Steven Walker",
        "Anna Ly",
        "Mikael Jagan",
    }
    people = [n for n in state.payload["@graph"] if n["@type"] == "schema:Person"]
    assert {n["schema:name"] for n in people} == expected
    repo = next(
        n for n in state.payload["@graph"] if n["@type"] == "schema:SoftwareSourceCode"
    )
    assert {r["@id"] for r in repo["schema:author"]} == {p["@id"] for p in people}
    assert "_document_author" not in str(state.payload)
    graphs = {g["@id"]: g["@graph"] for g in state.substrate["@graph"]}
    assert not any(g.endswith(":orcid") for g in graphs)
    raw = [
        n
        for n in graphs["urn:pulse:output:document-authors:github"]
        if n["@type"] == "schema:Person"
    ]
    assert {n["schema:name"] for n in raw} == expected
    assert all(n["pulse:orcidIdentifier"] == [n["@id"].split("/")[-1]] for n in raw)
    for check in (
        validate_layer(state.payload, Layer.CANONICAL),
        validate_substrate(state.substrate),
    ):
        assert not check.skipped
        assert check.conforms, check.violations


def test_exact_identity_is_reused_and_conflicts_remain_unresolved():
    url = "https://github.com/cran/lme4"
    iri = "https://orcid.org/0000-0001-8316-9503"
    other = "https://orcid.org/0000-0002-0210-0342"
    context = {
        "full_name": "cran/lme4",
        "aux_files": {
            "DESCRIPTION": f"Author: Douglas Bates [aut] (ORCID: <{iri}>)",
        },
    }
    person = {
        "id": "https://github.com/example",
        "pulse:orcidIdentifier": iri,
        "schema:name": "Existing Name",
    }
    same_name = {"id": other, "schema:name": "Douglas Bates"}
    buckets = {"repositories": [{"id": url}], "persons": [person, same_name]}
    assert recover_document_authors(buckets, context) == []
    assert buckets["persons"] == [person, same_name]
    assert buckets["repositories"][0]["schema:author"] == [person["id"]]
    assert person["_document_author"]["name"] == "Douglas Bates"
    person["identifiers"] = {"pulse:orcid": other}
    buckets["repositories"][0].pop("schema:author")
    assert recover_document_authors(buckets, context)
    assert "schema:author" not in buckets["repositories"][0]
    assert buckets["persons"] == [person, same_name]


def test_document_adds_github_assertion_to_existing_orcid_evidence():
    iri = "https://orcid.org/0000-0001-8316-9503"
    repo = "https://github.com/cran/lme4"
    person = {"id": iri, "type": "schema:Person", "schema:name": "D. Bates",
              "pulse:githubUsername": "https://github.com/example", "pulse:orcidIdentifier": iri}
    buckets = {"repositories": [{"id": repo}], "persons": [person]}
    context = {"full_name": "cran/lme4", "aux_files": {
        "DESCRIPTION": f"Author: Douglas Bates [aut] (ORCID: <{iri}>)",
    }}
    assert not recover_document_authors(buckets, context)
    nodes = project_raw([{**person, "@id": iri, "@type": "schema:Person"}], run_id="reuse")["@graph"]
    people = {n["pulse:partOfRun"]["@id"]: n for n in nodes if n["@type"] == "schema:Person"}
    for platform in ("github", "orcid"):
        assert people[f"urn:pulse:output:reuse:{platform}"]["pulse:orcidIdentifier"] == [iri.split("/")[-1]]
    assert "Douglas Bates" in people["urn:pulse:output:reuse:github"]["schema:name"]
    assert {n["pulse:platform"] for n in nodes if n["@type"] == "pulse:ExtractionOutput"} == {"pulse:GitHub", "pulse:ORCID"}


def test_duplicate_person_records_allow_one_document_author_reference():
    iri = "https://orcid.org/0000-0001-8316-9503"
    repo = {"id": "https://github.com/cran/lme4"}
    person = {"id": iri, "pulse:orcidIdentifier": iri, "pulse:githubUsername": "https://github.com/example"}
    context = {"full_name": "cran/lme4", "aux_files": {
        "DESCRIPTION": f"Author: Douglas Bates [aut] (ORCID: <{iri}>)",
    }}
    duplicate = dict(person)
    buckets = {"repositories": [repo], "persons": [person, duplicate]}
    assert not recover_document_authors(buckets, context)
    assert repo["schema:author"] == [iri]
    duplicate["pulse:githubUsername"] = "https://github.com/someone-else"
    repo.pop("schema:author")
    assert recover_document_authors(buckets, context)
    assert "schema:author" not in repo
