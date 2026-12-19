"""Hybrid must preserve the baseline and spend work only on missing facts."""

import asyncio
from copy import deepcopy

import pytest

from git_metadata_extractor.agents.llm.refiners.discovery import DiscoveredPerson
from git_metadata_extractor.pipeline.stages import refine_with_llm as stage
from git_metadata_extractor.pipeline.stages.models import ReconciledEntities
from git_metadata_extractor.validation.schema_validation import StrictSchemaValidator


@pytest.mark.parametrize("orcid", [None, "0000-0001-2345-6789", "https://orcid.org/0000-0001-2345-6789"])
def test_discovered_person_identifiers_survive_strict_validation(orcid):
    person, warning = stage._materialize_person(DiscoveredPerson(
        schema_name="Jane Doe", pulse_githubUsername="janedoe",
        pulse_orcidIdentifier=orcid, confidence=0.95,
    ), set())
    assert warning is None
    result = StrictSchemaValidator().validate("person", person)
    assert result.is_valid, result.errors
    assert person["pulse:githubUsername"] == "https://github.com/janedoe"
    if orcid:
        assert person["id"] == "https://orcid.org/0000-0001-2345-6789"


class Refiner:
    def __init__(self):
        self.ids = []

    async def run(self, *, refiner_input, **kwargs):
        self.ids.append(refiner_input.entity["id"])
        return {"schema:name": "Documented Name"}


def test_hybrid_skips_supported_names_and_caps_remaining_work(monkeypatch):
    monkeypatch.setenv("V2_HYBRID_MAX_ENTITIES", "2")
    monkeypatch.delenv("V2_HYBRID_EXTENDED_ENABLED", raising=False)
    persons = [{"id": "https://github.com/jane", "schema:name": "Jane Doe"}]
    persons.extend({"id": f"https://github.com/user{i}", "schema:name": f"user{i}"} for i in range(5))
    reconciled = ReconciledEntities(entities={"persons": persons})
    refiner = Refiner()
    result = asyncio.run(stage.run_refine_with_llm_stage(
        reconciled=reconciled, gathered_context={}, person_refiner=refiner,
    ))
    assert refiner.ids == ["https://github.com/user0", "https://github.com/user1"]
    assert result.reconciled.entities["persons"][0]["schema:name"] == "Jane Doe"
    assert result.reconciled.entities["persons"][3]["schema:name"] == "user2"
    assert any("limit" in warning for warning in result.warnings)


def test_hybrid_deadline_cancels_work_and_retains_baseline(monkeypatch):
    monkeypatch.setenv("V2_HYBRID_TIMEOUT_SECONDS", "0.02")
    cancelled = []

    class SlowRefiner:
        async def run(self, *, refiner_input, **kwargs):
            refiner_input.entity["schema:name"] = "Unaccepted edit"
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(True)

    baseline = ReconciledEntities(entities={"persons": [{
        "id": "https://github.com/jane", "schema:name": "jane",
    }]})
    before = deepcopy(baseline.model_dump())

    async def run():
        return await asyncio.wait_for(stage.run_refine_with_llm_stage(
            reconciled=baseline, gathered_context={}, person_refiner=SlowRefiner(),
        ), timeout=1)

    result = asyncio.run(run())
    assert baseline.model_dump() == before
    assert result.reconciled.model_dump() == before
    assert cancelled == [True]
    assert result.failed_count == 1
    assert any("deadline" in warning for warning in result.warnings)


def test_normal_hybrid_does_not_run_broad_passes(monkeypatch):
    monkeypatch.delenv("V2_HYBRID_EXTENDED_ENABLED", raising=False)

    async def forbidden(**kwargs):
        pytest.fail("Broad enrichment needs explicit opt-in")

    for name in ("_run_org_resolver_pass", "_run_rescue_pass", "_run_discovery_pass", "_run_repo_signals_pass"):
        monkeypatch.setattr(stage, name, forbidden)
    result = asyncio.run(stage.run_refine_with_llm_stage(
        reconciled=ReconciledEntities(
            entities={"persons": [{"id": "https://github.com/jane", "schema:name": "jane"}]},
            # The name the account committed under ties the refined name to it.
            contributions=[{
                "schema:author": "https://github.com/jane",
                "pulse:gitAuthorName": "Documented Name",
            }],
        ), gathered_context={}, person_refiner=Refiner(),
    ))
    assert result.reconciled.entities["persons"][0]["schema:name"] == "Documented Name"


@pytest.mark.parametrize("runtime", ["rule_based", "hybrid"])
def test_optional_model_work_cannot_escape_refinement_stage(monkeypatch, runtime):
    from git_metadata_extractor.pipeline import run as pipeline
    from git_metadata_extractor.pipeline.state import PipelineState
    from git_metadata_extractor.providers.detection.github_url_classifier import classify_github_url

    monkeypatch.setenv("V2_RESOLVE_BIO_TO_ROR_LLM", "true")
    state = PipelineState(
        run_id="bounded", runtime=runtime, providers=None,
        classification=classify_github_url("https://github.com/acme/project", probe_accounts=False),
    )
    bio_stage = next(s for s in pipeline.RESOLVER_CHAIN if s.name == "resolve_bio_to_ror_llm")
    assert not bio_stage.applies(state)

    async def infer(assembled, *, providers, parent_selector):
        assert parent_selector is None
        return assembled, []

    monkeypatch.setattr(pipeline, "infer_github_handle_parents", infer)
    asyncio.run(pipeline._github_handle_parents(state))



@pytest.mark.parametrize("failed", [False, True])
def test_hybrid_cache_respects_completion_and_changed_limits(tmp_path, monkeypatch, failed):
    from types import SimpleNamespace
    from git_metadata_extractor.pipeline import stages
    from git_metadata_extractor.providers.cache import ProviderCache
    from git_metadata_extractor.providers.runtime import build_provider_resources
    from git_metadata_extractor.services.extraction import ExtractionOptions, execute_extraction

    monkeypatch.setenv("V2_PIPELINE_CACHE_ENABLED", "true")
    monkeypatch.setenv("V2_HYBRID_REFINER_ENABLED", "true")
    monkeypatch.setenv("V2_SOURCE_MODE", "direct")
    monkeypatch.setenv("V2_HYBRID_MAX_ENTITIES", "2")

    async def refine(**kwargs):
        return stage.RefineWithLLMResult(
            reconciled=kwargs["reconciled"], failed_count=int(failed),
            warnings=["refine_with_llm: deadline"] if failed else [],
        )

    monkeypatch.setattr(stages, "run_refine_with_llm_stage", refine)

    async def run():
        resources = build_provider_resources(SimpleNamespace(), use_mock=True, include_rag=False)
        cache = ProviderCache(tmp_path / "cache.db")
        try:
            options = ExtractionOptions(source_url="https://github.com/octocat/Hello-World", agent_runtime="hybrid", read_only=True)
            first = await execute_extraction(options, providers=resources.bundle, cache=cache)
            second = await execute_extraction(options, providers=resources.bundle, cache=cache)
            assert first.response.output.model_dump(by_alias=True)["@graph"]
            assert not first.cache_hit
            assert second.cache_hit is (not failed)
            monkeypatch.setenv("V2_HYBRID_MAX_ENTITIES", "3")
            third = await execute_extraction(options, providers=resources.bundle, cache=cache)
            assert not third.cache_hit
        finally:
            await resources.aclose()

    asyncio.run(run())


def test_extended_failures_mark_refinement_incomplete(monkeypatch):
    monkeypatch.setenv("V2_HYBRID_EXTENDED_ENABLED", "true")
    monkeypatch.setenv("V2_REPO_SIGNALS_AGENT_MODE", "apply")

    async def unavailable(*args, **kwargs):
        raise stage.LLMRuntimeError("provider unavailable")

    async def missing_signals(*args, **kwargs):
        return None

    monkeypatch.setattr(stage.RescueRefinerAgent, "run", unavailable)
    monkeypatch.setattr(stage.DiscoveryRefinerAgent, "run", unavailable)
    monkeypatch.setattr(stage, "run_repo_signals", missing_signals)
    reconciled = ReconciledEntities(entities={
        "persons": [{"id": "https://github.com/jane", "schema:name": "Jane", "_dropped_affiliations": [
            {"membership_id": "jane__lab", "org_id": "lab", "org_name": "Lab"},
        ]}],
        "repositories": [{"id": "https://github.com/acme/repo", "schema:name": "repo"}],
    })
    result = asyncio.run(stage.run_refine_with_llm_stage(
        reconciled=reconciled, gathered_context={"repository": {"readme_content": "Jane works at Lab"}},
        person_refiner=Refiner(), repo_refiner=Refiner(),
    ))
    assert result.failed_count == 3
    assert result.by_type["rescue"]["failed"] == 1
    assert result.by_type["discovery"]["failed"] == 1
    assert result.by_type["repo_signals"]["failed"] == 1


def test_a_discovered_account_is_named_only_by_a_source_that_ties_the_name_to_it():
    proposal = DiscoveredPerson(schema_name="Lukas Rytz", pulse_githubUsername="lrytz", confidence=0.9)
    readme = stage._NameSources(texts=["- JVM backend: @sjrd, @tanishiking, @lrytz, @SolalPirelli"])
    person, note = stage._materialize_person(proposal, set(), name_sources=readme)
    assert person["id"] == "https://github.com/lrytz"
    assert person["schema:name"] == "lrytz"
    assert "Lukas Rytz" in note

    stated = stage._NameSources(texts=["16-Nov-2026 (by Lukas Rytz, [@lrytz](https://github.com/lrytz)):"])
    person, note = stage._materialize_person(proposal, set(), name_sources=stated)
    assert (person["schema:name"], note) == ("Lukas Rytz", None)

    committed = stage._NameSources(authored={"https://github.com/lrytz": {"lukas rytz"}})
    person, note = stage._materialize_person(proposal, set(), name_sources=committed)
    assert (person["schema:name"], note) == ("Lukas Rytz", None)


def test_a_discovered_author_with_an_email_is_tied_by_the_entry_that_gives_it():
    proposal = DiscoveredPerson(
        schema_name="Martí Bosch", pulse_githubUsername="martibosch",
        schema_email="marti.bosch@epfl.ch", confidence=0.85,
    )
    pyproject = stage._NameSources(texts=['authors = [\n  {name = "Martí Bosch", email = "marti.bosch@epfl.ch"}\n]'])
    person, note = stage._materialize_person(proposal, set(), name_sources=pyproject)
    assert (person["schema:name"], note) == ("Martí Bosch", None)
