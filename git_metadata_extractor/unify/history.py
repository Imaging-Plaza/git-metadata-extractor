"""Time and supersession: what a newer answer replaces.

The unifier used to union every run ever stored, so a value a source stopped
asserting stayed canonical forever, and a contested value was decided by which
record the store returned first. This module gives each record the time and
answer status of the output it came from, and decides which records a newer
answer replaces.

**When a newer record replaces an older one.** Both come from the same source
platform and from runs over the same seed, and the newer one's output has
`pulse:retrievalStatus pulse:AnsweredRetrieval`. The older record's values that
the newer one no longer asserts are withdrawn from that source.

- *Same platform*: a GitHub answer says nothing about what ORCID holds.
- *Same seed*: a run over repository A never asked about repository B's
  contributors. Without this condition, extracting A would withdraw the
  person's contributions to B, which is exactly the accumulation `UNION`
  exists for.
- *Answered*: a partial answer, a refusal or a skip says nothing about what is
  absent. Outputs from before the status existed have none and never replace
  anything.
- *Still describes the entity*: the newer record exists in the same cluster.
  An entity a source stops describing altogether is never withdrawn, because
  the substrate cannot yet tell "asked and found nothing" from "never asked".
- *Not kept when absent*: the policy's `kept_when_absent` properties
  (`pulse:hasContribution`) are never withdrawn. GitHub's contributor list is
  capped or of unknown completeness, so a person missing from a newer list has
  usually dropped past the cut-off; `unify.merge` carries those values forward
  from the superseded records.

**Which time.** The harvest time: the `prov:generatedAtTime` of the snapshot an
output used when it has one, else the output's own, else the run's start.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from pydantic import Field

from git_metadata_extractor.models import InternalModel
from git_metadata_extractor.unify.cluster import Record

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

ANSWERED = "https://open-pulse.epfl.ch/ontology#AnsweredRetrieval"


def parse_time(value: Any) -> datetime | None:
    """An `xsd:dateTime` lexical form as an aware UTC datetime, or None."""
    if value in (None, ""):
        return None
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


class OutputInfo(InternalModel, frozen=True):
    """One `pulse:ExtractionOutput`, as far as time and supersession need it."""

    graph: str
    run: str
    platform: str | None = None
    status: str | None = None
    observed_at: datetime | None = None
    seeds: frozenset[str] = Field(default_factory=frozenset)

    @property
    def answered(self) -> bool:
        return self.status in {ANSWERED, "pulse:AnsweredRetrieval"}


class Superseded(InternalModel, frozen=True):
    """A record a newer answer replaced, and the output that replaced it."""

    record: Record
    by: OutputInfo


class Withdrawal(InternalModel, frozen=True):
    """A canonical triple no remaining record asserts: a tombstone to write."""

    subject: str
    prop: str
    value: Any
    is_reference: bool
    #: The last output that asserted the value.
    source_graph: str
    invalidated_at: datetime | None
    invalidated_by: str

    @property
    def key(self) -> tuple[str, str, str, bool]:
        return (self.subject, self.prop, str(self.value), self.is_reference)


def observed_at(record: Record, outputs: Mapping[str, OutputInfo]) -> datetime | None:
    info = outputs.get(record.graph)
    return info.observed_at if info else None


def supersede(
    records: Sequence[Record],
    outputs: Mapping[str, OutputInfo],
) -> tuple[list[Record], list[Superseded]]:
    """Split one cluster's records into (kept, superseded). See the module docstring."""
    latest: dict[tuple[str, frozenset[str]], OutputInfo] = {}
    for record in records:
        info = outputs.get(record.graph)
        if not _comparable(info) or not info.answered:
            continue
        key = (info.platform, info.seeds)
        current = latest.get(key)
        if current is None or info.observed_at > current.observed_at:
            latest[key] = info

    kept: list[Record] = []
    superseded: list[Superseded] = []
    for record in records:
        info = outputs.get(record.graph)
        newer = latest.get((info.platform, info.seeds)) if _comparable(info) else None
        if newer is not None and info.observed_at < newer.observed_at:
            superseded.append(Superseded(record=record, by=newer))
        else:
            kept.append(record)
    return kept, superseded


def _comparable(info: OutputInfo | None) -> bool:
    return bool(info and info.platform and info.seeds and info.observed_at)


def withdrawals_for(  # noqa: PLR0913 — one keyword per piece of merge context
    *,
    subject: str,
    superseded: Iterable[Superseded],
    kept: Sequence[Record],
    eligible: Iterable[str],
    outputs: Mapping[str, OutputInfo],
    mapping: Mapping[str, str] | None = None,
) -> list[Withdrawal]:
    """Values only superseded records asserted, as tombstones on `subject`.

    `eligible` is the properties that can reach canonical for this type and are
    not aggregated: a `pulse:contributionCount` of 40 replaced by 43 is a newer
    total, not a withdrawn fact. `mapping` renames references the way
    `unify.remap` renamed the canonical graph, so a tombstone quotes the triple
    as canonical would have held it.
    """
    allowed = set(eligible)
    still = {
        (prop, _key(value))
        for record in kept
        for prop in record.properties
        for value in record.values(prop)
    }
    rename = mapping or {}
    found: dict[tuple[str, str, bool], Withdrawal] = {}
    for item in superseded:
        record = item.record
        for prop, raw in record.properties.items():
            if prop not in allowed:
                continue
            for value, reference in _values_with_kind(raw):
                if (prop, _key(value)) in still:
                    continue
                quoted = rename.get(value, value) if reference else value
                withdrawal = Withdrawal(
                    subject=subject,
                    prop=prop,
                    value=quoted,
                    is_reference=reference,
                    source_graph=record.graph,
                    invalidated_at=item.by.observed_at,
                    invalidated_by=item.by.run,
                )
                key = (prop, _key(quoted), reference)
                previous = found.get(key)
                if previous is None or _later(
                    record.graph,
                    previous.source_graph,
                    outputs,
                ):
                    found[key] = withdrawal
    return list(found.values())


def _values_with_kind(raw: Any) -> list[tuple[Any, bool]]:
    items = raw if isinstance(raw, list) else [raw]
    out: list[tuple[Any, bool]] = []
    for item in items:
        if isinstance(item, dict):
            if item.get("@id"):
                out.append((str(item["@id"]), True))
        elif item not in (None, ""):
            out.append((item, False))
    return out


def _key(value: Any) -> str:
    return f"{type(value).__name__}:{value}"


def _later(graph: str, other: str, outputs: Mapping[str, OutputInfo]) -> bool:
    mine, theirs = outputs.get(graph), outputs.get(other)
    if not (mine and theirs and mine.observed_at and theirs.observed_at):
        return False
    return mine.observed_at > theirs.observed_at


__all__ = [
    "ANSWERED",
    "OutputInfo",
    "Superseded",
    "Withdrawal",
    "observed_at",
    "parse_time",
    "supersede",
    "withdrawals_for",
]
