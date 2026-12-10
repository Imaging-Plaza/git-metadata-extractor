"""How a source answered a run, recorded on its `pulse:ExtractionOutput`.

Before ontology patch 11 an output existed only when its source contributed an
entity, so "Infoscience refused every call" and "Infoscience has no record"
produced the same substrate: nothing. The unifier cannot withdraw a value on an
absence it cannot interpret, so each output now says how its source answered,
and a source the run asked always has an output, empty or not.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from git_metadata_extractor.observation.evidence import (
    failure_outcome,
    observe_provider,
)
from git_metadata_extractor.observation.query_log import QueryLog, query_log_var
from git_metadata_extractor.pipeline.stages.extraction_run import build_extraction_run
from git_metadata_extractor.pipeline.stages.raw_projection import (
    extraction_output_iri,
)
from git_metadata_extractor.pipeline.stages.retrieval_status import (
    ANSWERED,
    PARTIALLY_ANSWERED,
    REFUSED,
    SKIPPED,
    observed_retrieval_statuses,
    retrieval_statuses,
)
from git_metadata_extractor.pipeline.stages.substrate import (
    build_substrate,
    meta_graph_iri,
)
from git_metadata_extractor.providers.base import (
    ProviderError,
    ProviderNotFoundError,
    ProviderPermissionError,
    ProviderRateLimitError,
)
from git_metadata_extractor.schema import load_generated_context
from git_metadata_extractor.validation import raw_shapes_available, validate_substrate

RUN_ID = "status-run"
META = meta_graph_iri(RUN_ID)


def _query(service: str, status: str, outcome: str | None = None) -> dict[str, Any]:
    query: dict[str, Any] = {"service": service, "status": status}
    if outcome:
        query["outcome"] = outcome
    return query


# --------------------------------------------------------------------------
# classifying one call
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (ProviderNotFoundError("no such user"), "not_found"),
        (ProviderRateLimitError("slow down"), "rate_limited"),
        (ProviderPermissionError("forbidden"), "denied"),
        (ProviderError("WAF challenge"), "error"),
        (TimeoutError("connect timeout"), "error"),
    ],
)
def test_a_failed_call_is_classified_by_its_exception(
    error: Exception,
    outcome: str,
) -> None:
    assert failure_outcome(error) == outcome


def test_the_trace_records_a_not_found_as_its_own_outcome() -> None:
    """A 404 for `@SwissDataScienceCenter` used to read like a refusal."""

    class GitHub:
        def get_user(self, username: str) -> dict[str, Any]:
            raise ProviderNotFoundError(username)

    log = QueryLog(run_id=RUN_ID, extract_full_path="https://github.com/acme/tool")
    token = query_log_var.set(log)
    try:
        with pytest.raises(ProviderNotFoundError):
            observe_provider(GitHub(), "github").get_user("Swiss Data Science Center")
        statuses = observed_retrieval_statuses()
    finally:
        query_log_var.reset(token)

    [query] = log.evidence.queries.values()
    assert (query["status"], query["outcome"]) == ("failed", "not_found")
    assert statuses is not None
    assert statuses["pulse:GitHub"] == ANSWERED


def test_outside_a_request_nothing_is_claimed() -> None:
    assert observed_retrieval_statuses() is None


# --------------------------------------------------------------------------
# one status per platform
# --------------------------------------------------------------------------


def test_every_call_answered_is_answered() -> None:
    statuses = retrieval_statuses(
        [
            _query("github.get_repository", "success"),
            _query("github.get_user", "failed", "not_found"),
        ],
    )
    assert statuses["pulse:GitHub"] == ANSWERED


def test_some_answered_and_some_refused_is_partial() -> None:
    statuses = retrieval_statuses(
        [
            _query("infoscience.search_person", "success"),
            _query("infoscience.search_orgunit", "failed", "error"),
        ],
    )
    assert statuses["pulse:Infoscience"] == PARTIALLY_ANSWERED


def test_nothing_answered_is_refused() -> None:
    """The Lausanne run on 7 December: a CAPTCHA, then a cooldown."""
    statuses = retrieval_statuses(
        [_query("infoscience.search_person", "failed", "error") for _ in range(5)],
    )
    assert statuses["pulse:Infoscience"] == REFUSED


def test_an_always_reported_source_nobody_asked_is_skipped() -> None:
    statuses = retrieval_statuses([_query("github.get_repository", "success")])
    assert statuses["pulse:ORCID"] == SKIPPED
    assert statuses["pulse:ROR"] == SKIPPED


def test_an_unsettled_call_is_neither_answer_nor_refusal() -> None:
    """An LLM tool's `attempted` record has no outcome of its own."""
    statuses = retrieval_statuses([_query("orcid.search_persons", "attempted")])
    assert statuses["pulse:ORCID"] == SKIPPED


def test_a_source_the_policy_does_not_map_gets_no_status() -> None:
    statuses = retrieval_statuses(
        [
            _query("package_registry.get_pypi_package", "success"),
            _query("duckduckgo.search", "success"),
        ],
    )
    assert set(statuses) == {
        "pulse:GitHub",
        "pulse:ORCID",
        "pulse:ROR",
        "pulse:Infoscience",
    }


def test_an_index_backed_source_maps_to_its_platform() -> None:
    statuses = retrieval_statuses([_query("openalex_rag.search", "success")])
    assert statuses["pulse:OpenAlex"] == ANSWERED


# --------------------------------------------------------------------------
# on the outputs
# --------------------------------------------------------------------------


def _repository() -> list[dict[str, Any]]:
    return [
        {
            "@id": "https://github.com/acme/tool",
            "@type": "schema:SoftwareSourceCode",
            "schema:name": "tool",
            "pulse:githubRepositoryHandle": "https://github.com/acme/tool",
        },
    ]


def _outputs(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    meta = next(entry["@graph"] for entry in doc["@graph"] if entry["@id"] == META)
    return {
        node["@id"]: node
        for node in meta
        if node.get("@type") == "pulse:ExtractionOutput"
    }


def test_a_refused_source_gets_an_output_with_nothing_in_it() -> None:
    doc = build_substrate(
        _repository(),
        run_id=RUN_ID,
        context=load_generated_context(),
        retrieval={"pulse:GitHub": ANSWERED, "pulse:Infoscience": REFUSED},
    )
    outputs = _outputs(doc)
    infoscience = extraction_output_iri(RUN_ID, "pulse:Infoscience")

    assert outputs[infoscience]["pulse:retrievalStatus"] == REFUSED
    # No named graph: the slice is empty, and the output says why.
    assert infoscience not in {entry["@id"] for entry in doc["@graph"]}
    github = extraction_output_iri(RUN_ID, "pulse:GitHub")
    assert outputs[github]["pulse:retrievalStatus"] == ANSWERED


def test_an_output_whose_source_was_not_asked_is_skipped() -> None:
    """ORCID data attributed from a GitHub profile, with no ORCID call made."""
    person = {
        "@id": "https://orcid.org/0000-0002-1825-0097",
        "@type": "schema:Person",
        "schema:name": "Jane Doe",
        "pulse:orcidIdentifier": "0000-0002-1825-0097",
        "pulse:githubUsername": "https://github.com/jane",
    }
    doc = build_substrate(
        [person],
        run_id=RUN_ID,
        context=load_generated_context(),
        retrieval={"pulse:GitHub": ANSWERED},
    )
    orcid = extraction_output_iri(RUN_ID, "pulse:ORCID")
    assert _outputs(doc)[orcid]["pulse:retrievalStatus"] == SKIPPED


def test_an_unobserved_run_claims_no_status() -> None:
    doc = build_substrate(
        _repository(),
        run_id=RUN_ID,
        context=load_generated_context(),
    )
    assert all("pulse:retrievalStatus" not in node for node in _outputs(doc).values())


def test_outputs_with_a_status_conform_to_the_raw_shapes() -> None:
    """Patch 11 puts `pulse:retrievalStatus` on the closed ExtractionOutputShape."""
    if not raw_shapes_available():
        pytest.skip("ontology submodule not prepared")
    run_doc = build_extraction_run(
        run_id=RUN_ID,
        seeds=["https://github.com/acme/tool"],
        started_at=datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc),
        ended_at=datetime(2026, 12, 7, 9, 1, tzinfo=timezone.utc),
        package_name="git-metadata-extractor",
        package_version="4.3.0",
    )
    doc = build_substrate(
        _repository(),
        run_id=RUN_ID,
        context=load_generated_context(),
        run_nodes=run_doc["@graph"],
        generated_at="2026-12-07T09:01:00Z",
        retrieval={
            "pulse:GitHub": ANSWERED,
            "pulse:ORCID": SKIPPED,
            "pulse:ROR": PARTIALLY_ANSWERED,
            "pulse:Infoscience": REFUSED,
        },
    )
    result = validate_substrate(doc)
    assert result.conforms, result.violations


def test_a_status_from_the_wrong_enumeration_is_a_violation() -> None:
    if not raw_shapes_available():
        pytest.skip("ontology submodule not prepared")
    run_doc = build_extraction_run(
        run_id=RUN_ID,
        seeds=["https://github.com/acme/tool"],
        started_at=datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc),
        ended_at=datetime(2026, 12, 7, 9, 1, tzinfo=timezone.utc),
        package_name="git-metadata-extractor",
        package_version="4.3.0",
    )
    doc = build_substrate(
        _repository(),
        run_id=RUN_ID,
        context=load_generated_context(),
        run_nodes=run_doc["@graph"],
        retrieval={"pulse:GitHub": "pulse:GitLab"},
    )
    result = validate_substrate(doc)
    assert not result.conforms
    assert any("retrievalStatus" in str(v) for v in result.violations)
