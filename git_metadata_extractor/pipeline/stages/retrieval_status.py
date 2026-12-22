"""How each source answered one run, for its `pulse:ExtractionOutput`.

An output whose source refused looked exactly like an output whose source had
nothing to say: both were absent from the substrate. The unifier cannot
withdraw a value on the strength of an absence unless it knows the source was
asked and answered, so each output now carries `pulse:retrievalStatus`
(ontology patch 11), derived here from the run's evidence trace.

Per platform, over the provider calls the policy maps to it:

- **answered**: every call succeeded. A not-found is an answer, since the source
  was asked and holds no such record (`ProviderNotFoundError`).
- **partially answered**: some calls answered, others failed or were refused.
- **refused**: calls were made and none answered.
- **skipped**: no call was made.

Calls the trace has not settled (an LLM tool's `attempted` record, a call still
`running`) count for nothing: they are neither an answer nor a refusal.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from git_metadata_extractor.mapping import load_policy

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

ANSWERED = "pulse:AnsweredRetrieval"
PARTIALLY_ANSWERED = "pulse:PartiallyAnsweredRetrieval"
REFUSED = "pulse:RefusedRetrieval"
SKIPPED = "pulse:SkippedRetrieval"

_RULE = load_policy("policies.ontology").retrieval_status


def _answered(query: Mapping[str, object]) -> bool | None:
    """True for an answer, False for a refusal, None when it is neither yet."""
    status = query.get("status")
    if status == "success":
        return True
    if status == "failed":
        return query.get("outcome") == "not_found"
    return None


def retrieval_statuses(queries: Iterable[Mapping[str, object]]) -> dict[str, str]:
    """`platform -> status IRI` for every platform asked, plus the always-reported.

    `queries` are the evidence trace's query records. A platform the policy
    always reports gets `SKIPPED` when no call reached it; other platforms
    appear only when asked.
    """
    answers: dict[str, list[bool]] = {}
    for query in queries:
        service = str(query.get("service") or "")
        platform = _RULE.platform_by_service.get(service.split(".", 1)[0])
        outcome = _answered(query)
        if platform is None or outcome is None:
            continue
        answers.setdefault(platform, []).append(outcome)

    statuses = dict.fromkeys(_RULE.always_reported, SKIPPED)
    for platform, outcomes in answers.items():
        if all(outcomes):
            statuses[platform] = ANSWERED
        elif any(outcomes):
            statuses[platform] = PARTIALLY_ANSWERED
        else:
            statuses[platform] = REFUSED
    return statuses


def observed_retrieval_statuses() -> dict[str, str] | None:
    """The statuses for the request in progress, or None outside a request.

    None means "not observed", which leaves outputs without a status rather
    than claiming every source was skipped.
    """
    from git_metadata_extractor.observation.evidence import (  # noqa: PLC0415
        get_trace,
    )

    trace = get_trace()
    if trace is None:
        return None
    return retrieval_statuses(list(trace.queries.values()))


__all__ = [
    "ANSWERED",
    "PARTIALLY_ANSWERED",
    "REFUSED",
    "SKIPPED",
    "observed_retrieval_statuses",
    "retrieval_statuses",
]
