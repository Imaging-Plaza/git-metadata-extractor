"""Turn a cluster into one canonical node, and say why each value won.

The type-agnostic other half. Three jobs, in order:

1. **Name it.** Promote the cluster's identity to the best available global id —
   `ORCID → ROR → DOI → else the first source IRI`. Same priority
   `canonicalization/id_resolution.py` applies per request, deliberately: under
   the decision recorded for phase 4, extraction keeps its own resolution, so
   the two agree wherever they see the same evidence and diverge only where the
   unifier saw more. `owl:sameAs` carries the divergence.
2. **Merge each property** by its `Disposition` — union, select, or drop.
3. **Record the selections.** A chosen value is a *derived* fact: it is not
   what any one source said, it is what the unifier decided among what several
   said. `PROVENANCE_ARCHITECTURE.md` requires that decision be recoverable,
   so every SELECT emits a `Selection` naming the winner, the losers and the
   rule. Phase 5 writes those into `graph:prov`; this module only has to make
   them, which is why they come back beside the node instead of inside it.

**Unions need no record.** A union asserts everything every source asserted, so
each triple is still attributed by the named graph it came from — the "derived
only" grain the cost profile specifies. Reifying them would multiply storage
for information the substrate already holds.

**Newer answers replace older ones.** Given the outputs' times and statuses,
`unify.history.supersede` drops the records a newer, fully answered run over
the same seed replaced, before any property is merged. A value only those
records asserted becomes a `Withdrawal`, which the provenance writer records as
a tombstone. Identity (the canonical IRI and its aliases) still comes from every
record, so an id a source used once stays followable.

**Recency and ties.** For the policy's recency properties the latest observed
value wins. Wherever two different values are equally good, by time or by
completeness, the choice is recorded as a tie and made by a stable order, never
by the order the store returned the records in.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

from pydantic import Field

from git_metadata_extractor.mapping import load_policy
from git_metadata_extractor.models import InternalModel
from git_metadata_extractor.unify.cluster import Cluster, Record, identity_iri
from git_metadata_extractor.unify.history import (
    Withdrawal,
    observed_at,
    supersede,
    withdrawals_for,
)
from git_metadata_extractor.unify.policy import (
    Disposition,
    canonical_properties_for,
    single_valued_for,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from datetime import datetime

    from git_metadata_extractor.unify.cluster import Record
    from git_metadata_extractor.unify.history import OutputInfo, Superseded
    from git_metadata_extractor.unify.policy import MergePolicy, TypeResolver

#: How a winner was chosen, for the provenance record. Ordered weakest-last so
#: a reader can tell a real decision from a formality.
logger = logging.getLogger(__name__)

RULE_ONLY_CANDIDATE = "only-candidate"
#: The value given by the only records from the most authoritative source
#: (`authority`): a ROR record over a GitHub display name, and any real name
#: over a GitHub login standing in for one.
RULE_AUTHORITY = "authority"
RULE_LATEST_OBSERVATION = "latest-observation"
RULE_MOST_COMPLETE_SOURCE = "most-complete-source"
#: Two or more different values were equally good, by time or by completeness.
#: The winner is the first in a stable order, and the record says it was a tie.
RULE_TIE = "tie"
RULE_FIRST_STABLE = "first-stable"


class Selection(InternalModel, frozen=True):
    """One contested property, resolved. The unit phase 5 will reify."""

    subject: str
    prop: str
    winner: Any
    losers: tuple[Any, ...]
    rule: str
    #: The named graph the winning value came from — the link back to a source.
    source_graph: str | None = None

    @property
    def contested(self) -> bool:
        """Whether anything was actually decided, as opposed to copied."""
        return bool(self.losers)


class MergedEntity(InternalModel):
    """A canonical node plus everything needed to explain and link it."""

    iri: str
    entity_type: str
    properties: dict[str, Any] = Field(default_factory=dict)
    #: Source IRIs that are not the canonical one. Each becomes an
    #: `owl:sameAs` subproperty edge, so an id this run re-identified stays
    #: followable — the bridge the id-migration decision requires.
    aliases: tuple[str, ...] = ()
    selections: tuple[Selection, ...] = ()
    graphs: tuple[str, ...] = ()
    #: Substrate properties the closed canonical shape has no slot for. Not
    #: lost — the substrate keeps them — but worth surfacing, because a
    #: property being dropped for every entity of a type usually means the
    #: projection and the shapes disagree rather than that the data is odd.
    dropped: tuple[str, ...] = ()
    #: Values a newer answer withdrew, for the provenance writer's tombstones.
    withdrawals: tuple[Withdrawal, ...] = ()
    #: How many of the cluster's records a newer answer replaced.
    superseded: int = 0

    def as_jsonld(self) -> dict[str, Any]:
        """The canonical node. **Without** the identity-link edges.

        Those go to `graph:prov` as plain triples — which is what the ontology
        says ("Plain triple in graph:prov, not a quoted-triple annotation") and
        also what the shapes require: `PersonShape` and `OrganizationShape` are
        `sh:closed` and ignore only `( rdf:type owl:sameAs )`, so
        `pulse:samePersonAs` is rejected — it is a subproperty of
        `skos:exactMatch` (patch 09), and even under the `owl:sameAs` reading it
        superseded, a *subproperty* is not the ignored term itself.

        This method emitted them until `unify/provenance.py` existed, and the
        canonical graph still validated at 0 violations, because the 120-repo
        corpus never produced a rename and so never emitted one. A latent
        closed-shape violation waiting for the first cross-run identity merge.
        """
        return {"@id": self.iri, "@type": self.entity_type, **self.properties}


def _identifier_count(record: Record, resolver: TypeResolver) -> int:
    """How many of the type's match keys this record actually carries.

    The prototype in `dev/.../deduplication/` scored completeness this way and
    its docstring is worth preserving: *number* of identifiers first, priority
    weight only as a tie-break, so a record with a GitHub profile and an
    Infoscience id beats one with an ORCID alone. Recovered from bytecode —
    the sources are gone.
    """
    return sum(1 for key in resolver.match_keys if record.values(key))


def _promoted_iri(
    cluster: Cluster, resolver: TypeResolver, *, same_iri: Callable[[str], str] = identity_iri,
) -> tuple[str, tuple[str, ...]]:
    """(canonical IRI, the other source IRIs) for this cluster.

    `same_iri` is the form the cluster's IRIs were compared in, and the
    canonical IRI is in that form: an edge clustered by the id its endpoints
    give it is named by that id, so no alias of it is its own final name."""
    for prop in resolver.id_priority:
        for value in cluster.values(prop):
            promoted = _iri_for(prop, value)
            if promoted:
                return promoted, _aliases(cluster, promoted)
    # Nothing to promote to. Prefer the most authoritative kind of IRI (an
    # Infoscience unit over a GitHub account), then one that is not a `urn:`
    # stub: a `urn:pulse:` id is what extraction falls back to when it knows
    # no global identifier, so any real URL in the cluster is a better name.
    ordered = sorted(
        cluster.iris,
        key=lambda iri: (resolver.iri_rank(iri), iri.startswith("urn:"), iri),
    )
    canonical = same_iri(ordered[0])
    return canonical, _aliases(cluster, canonical)


def _aliases(cluster: Cluster, canonical: str) -> tuple[str, ...]:
    """Every IRI the cluster's records used, and its identity form, but `canonical`.

    Both spellings: the one a run wrote is how older data refers to the
    entity, and the identity form is how the references this pass read do.
    """
    seen: dict[str, None] = {}
    for iri in cluster.iris:
        seen.setdefault(iri, None)
        seen.setdefault(identity_iri(iri), None)
    return tuple(iri for iri in seen if iri != canonical)


#: Bare identifier value -> the IRI form the canonical layer uses as a node id.
#: v3 stores identifiers bare (§2.4 of the requirements) while node ids stay
#: URLs, so promotion has to re-expand exactly one of them.
_IRI_TEMPLATES = load_policy("policies.merge").iri_templates


def _iri_for(prop: str, value: Any) -> str | None:
    template = _IRI_TEMPLATES.get(prop)
    if template is None or not isinstance(value, str) or not value:
        return None
    return template.format(value)


def _select(  # noqa: PLR0913 — the recency inputs are keyword-only extras
    cluster: Cluster,
    prop: str,
    resolver: TypeResolver,
    subject: str,
    *,
    outputs: Mapping[str, OutputInfo] | None = None,
    recency: bool = False,
) -> tuple[Any, Selection | None]:
    """Choose one value for `prop`, and describe the choice."""
    every = cluster.values(prop)
    if not every:
        return None, None
    cluster = _authoritative(cluster, prop, resolver)
    candidates = cluster.values(prop)
    if len(candidates) == 1:
        return candidates[0], Selection(
            subject=subject,
            prop=prop,
            winner=candidates[0],
            losers=tuple(value for value in every if value != candidates[0]),
            rule=RULE_ONLY_CANDIDATE if len(every) == 1 else RULE_AUTHORITY,
            source_graph=_graph_asserting(cluster, prop, candidates[0], outputs),
        )

    if recency and outputs:
        latest = _select_latest(cluster, prop, subject, candidates, outputs)
        if latest is not None:
            if len(every) > len(candidates):
                latest = latest.model_copy(update={
                    "losers": tuple(value for value in every if value != latest.winner),
                })
            return latest.winner, latest

    best_value, rule = _select_most_complete(cluster, prop, resolver, candidates)
    losers = tuple(value for value in every if value != best_value)
    return best_value, Selection(
        subject=subject,
        prop=prop,
        winner=best_value,
        losers=losers,
        rule=rule,
        source_graph=_graph_asserting(cluster, prop, best_value, outputs),
    )


def _authoritative(cluster: Cluster, prop: str, resolver: TypeResolver) -> Cluster:
    """The best-ranked records among those that give `prop`.

    A ROR record names a ROR organisation, an ORCID record a person; a GitHub
    display name counts only where no better-ranked record gives one. The
    rules after this one (recency, completeness) decide among what is left.
    """
    giving = [record for record in cluster.records if record.values(prop)]
    if prop == _NAME:
        giving = _named(giving, _logins(cluster))
    if not giving:
        return cluster
    if resolver.authority:
        best = min(resolver.rank(record) for record in giving)
        giving = [record for record in giving if resolver.rank(record) == best]
    if len(giving) == len(cluster.records):
        return cluster
    return Cluster(entity_type=cluster.entity_type, records=giving)


_NAME = "schema:name"

#: A GitHub account, as an account IRI or a profile IRI, in identity form.
_LOGIN_RE = re.compile(r"^(?:https://github\.com/|urn:pulse:[a-z-]+:github:)([a-z0-9-]{1,39})$")


def _logins(cluster: Cluster) -> set[str]:
    """The GitHub logins of the accounts the cluster's records are or point to."""
    found: set[str] = set()
    for record in cluster.records:
        refs = [record.iri, *record.values("pulse:hasProfile"), *record.values("pulse:hasOrganizationProfile")]
        for ref in refs:
            if isinstance(ref, str) and (match := _LOGIN_RE.match(identity_iri(ref))):
                found.add(match[1])
    return found


def _named(records: list[Record], logins: set[str]) -> list[Record]:
    """`records` without those whose name is only the account's login.

    GitHub shows the login where an account has no display name, and a run
    that read only GitHub files that as the name (`supermaxiste`). It is a
    name only when nothing better is known: a record that gives a real name,
    from any source and however long ago, outranks it.
    """
    if not logins:
        return records
    named = [
        record
        for record in records
        if any(str(value).casefold() not in logins for value in record.values(_NAME))
    ]
    return named or records


def _select_most_complete(
    cluster: Cluster,
    prop: str,
    resolver: TypeResolver,
    candidates: Sequence[Any],
) -> tuple[Any, str]:
    """The value from the most complete record, and the rule that chose it.

    The source that knew the most about this entity is the one most likely to
    be right about any single field. Records equally complete but disagreeing
    are a tie, decided by a stable order rather than by iteration order, so two
    runs of the unifier over the same store agree and the record says so.
    """
    best_score = -1
    best_values: dict[str, Any] = {}
    for record in cluster.records:
        values = record.values(prop)
        if not values:
            continue
        score = _identifier_count(record, resolver)
        if score > best_score:
            best_score, best_values = score, {}
        if score == best_score:
            best_values.setdefault(str(values[0]), values[0])
    if not best_values or best_score == 0:
        return min(candidates, key=str), RULE_FIRST_STABLE
    winner = min(best_values.values(), key=str)
    return winner, RULE_TIE if len(best_values) > 1 else RULE_MOST_COMPLETE_SOURCE


def _select_latest(
    cluster: Cluster,
    prop: str,
    subject: str,
    candidates: Sequence[Any],
    outputs: Mapping[str, OutputInfo],
) -> Selection | None:
    """The most recently observed value, or None when no candidate has a time.

    A value's time is the latest output that asserted it. Values with no known
    time count as older than any known one. Several values at the latest time
    are a tie (two sources in one run disagreeing, say), recorded as such.
    """
    when: dict[str, datetime] = {}
    for record in cluster.records:
        moment = observed_at(record, outputs)
        if moment is None:
            continue
        for value in record.values(prop):
            key = str(value)
            if key not in when or moment > when[key]:
                when[key] = moment
    if not when:
        return None
    top = max(when.values())
    newest = [value for value in candidates if when.get(str(value)) == top]
    winner = min(newest, key=str)
    return Selection(
        subject=subject,
        prop=prop,
        winner=winner,
        losers=tuple(value for value in candidates if value != winner),
        rule=RULE_TIE if len(newest) > 1 else RULE_LATEST_OBSERVATION,
        source_graph=_graph_asserting(cluster, prop, winner, outputs),
    )


#: The rule name recorded for an aggregated value. Distinct from the SELECT
#: rules because nothing was *chosen*: the answer is a property of the whole
#: candidate set, not of the source that supplied the winner.
RULE_AGGREGATED = "aggregated"


def _aggregate(
    cluster: Cluster,
    prop: str,
    disposition: Disposition,
    subject: str,
) -> tuple[Any, Selection | None]:
    """The extremum of `prop` across the cluster, and a record of it.

    Comparable values only. A `pulse:contributionCount` that arrived as a
    string from one source and an integer from another cannot be ordered, and
    guessing a coercion here would silently pick by lexical order — so mixed
    types fall back to the SELECT path, where the choice is at least explained.
    """
    candidates = cluster.values(prop)
    if not candidates:
        return None, None
    kinds = {type(value) for value in candidates}
    if len(kinds) > 1 or not all(
        isinstance(value, (int, float, str)) for value in candidates
    ):
        logger.debug(
            "aggregate: %s has mixed value types %s; falling back to select",
            prop,
            sorted(kind.__name__ for kind in kinds),
        )
        return None, None
    winner = (
        max(candidates) if disposition is Disposition.MAX else min(candidates)
    )
    losers = tuple(value for value in candidates if value != winner)
    return winner, Selection(
        subject=subject,
        prop=prop,
        winner=winner,
        losers=losers,
        rule=f"{RULE_AGGREGATED}:{disposition.value}",
        source_graph=_graph_asserting(cluster, prop, winner),
    )


def _graph_asserting(
    cluster: Cluster,
    prop: str,
    value: Any,
    outputs: Mapping[str, OutputInfo] | None = None,
) -> str | None:
    """The graph a value came from: the latest one, when times are known."""
    graphs = [record for record in cluster.records if value in record.values(prop)]
    if not graphs:
        return None
    if outputs:
        timed = [r for r in graphs if observed_at(r, outputs) is not None]
        if timed:
            return max(timed, key=lambda r: observed_at(r, outputs)).graph
    return graphs[0].graph


def _is_reference(cluster: Cluster, prop: str) -> bool:
    """Whether this property's values were `{"@id": ...}` in the substrate.

    Read off the data rather than the shapes: `Record.values` flattens a
    reference to its IRI string, so the node has to be rebuilt in the form it
    came in or the JSON-LD context will serialise an edge as a literal — the
    same defect the reader's property-level `sh:or` bug caused (§3c).
    """
    for record in cluster.records:
        raw = record.properties.get(prop)
        items = raw if isinstance(raw, list) else [raw]
        for item in items:
            if isinstance(item, dict) and item.get("@id"):
                return True
    return False


def merge_cluster(
    cluster: Cluster,
    policy: MergePolicy,
    *,
    capped: Iterable[str] | None = None,
    outputs: Mapping[str, OutputInfo] | None = None,
    same_iri: Callable[[str], str] = identity_iri,
) -> MergedEntity:
    """Collapse one cluster into a canonical node.

    `capped` is the set of properties the shapes give `sh:maxCount 1` **for
    this type**; anything in it is forced to SELECT, because a union would
    produce a graph the closed canonical shapes reject. It defaults to the
    generated cap set for the cluster's type, which is the right answer — pass
    it explicitly only to test the override.

    `outputs` describes the output graph each record came from: its time, its
    retrieval status and its run's seeds. With it, records a newer answer
    replaced are left out of every property and their unique values become
    withdrawals, and recency properties pick the latest value. Without it the
    merge is the time-blind union it always was.
    """
    resolver = policy.resolvers[cluster.entity_type]
    capped_set = (
        set(capped) if capped is not None else set(single_valued_for(cluster.entity_type))
    )
    # What the closed canonical shape can actually hold. The substrate's entity
    # shapes are open, so it may carry properties canonical has no slot for —
    # copying one through publishes a graph the enforcing gate then refuses.
    allowed = canonical_properties_for(cluster.entity_type)
    iri, aliases = _promoted_iri(cluster, resolver, same_iri=same_iri)
    kept, superseded = supersede(cluster.records, outputs or {})
    kept = [*kept, *_kept_when_absent(superseded, policy.kept_when_absent)]
    current = Cluster(entity_type=cluster.entity_type, records=kept)

    properties: dict[str, Any] = {}
    selections: list[Selection] = []
    dropped: list[str] = []
    for prop in _properties_in(current.records):
        if allowed and prop not in allowed:
            # Not a loss: the substrate keeps it, and the substrate is the
            # durable layer. This is the layering doing its job — canonical is
            # the closed, queryable projection of it.
            dropped.append(prop)
            continue
        value, selection = _merge_property(
            current,
            prop,
            policy=policy,
            resolver=resolver,
            capped_set=capped_set,
            subject=iri,
            outputs=outputs,
        )
        if value is not None:
            properties[prop] = value
        if selection is not None:
            selections.append(selection)

    if dropped:
        logger.debug(
            "merge: %s dropped %s — not declared by the canonical shape",
            iri,
            sorted(dropped),
        )
    withdrawals = withdrawals_for(
        subject=iri,
        superseded=superseded,
        kept=kept,
        eligible=[
            prop
            for prop in _properties_in([item.record for item in superseded])
            if (not allowed or prop in allowed)
            and policy.disposition(prop, capped=prop in capped_set)
            in {Disposition.UNION, Disposition.SELECT}
        ],
        outputs=outputs or {},
    )
    return MergedEntity(
        iri=iri,
        entity_type=cluster.entity_type,
        properties=properties,
        aliases=aliases,
        selections=tuple(selections),
        graphs=tuple(cluster.graphs),
        dropped=tuple(sorted(dropped)),
        withdrawals=tuple(withdrawals),
        superseded=len(superseded),
    )


def _merge_property(  # noqa: PLR0913, PLR0911 — four dispositions, four exits
    cluster: Cluster,
    prop: str,
    *,
    policy: MergePolicy,
    resolver: TypeResolver,
    capped_set: set[str],
    subject: str,
    outputs: Mapping[str, OutputInfo] | None = None,
) -> tuple[Any, Selection | None]:
    """One property, merged per its disposition. Returns (value, record).

    Split out of `merge_cluster` so the four dispositions read as four
    branches rather than as one function over ruff's complexity threshold.
    A `None` value means "emit nothing for this property".
    """
    capped = prop in capped_set
    disposition = policy.disposition(prop, capped=capped)
    if disposition is Disposition.PER_RUN:
        return None, None

    reference = _is_reference(cluster, prop)
    if disposition is Disposition.UNION:
        values = cluster.values(prop)
        if not values:
            return None, None
        return [{"@id": value} if reference else value for value in values], None

    if disposition in {Disposition.MAX, Disposition.MIN}:
        value, selection = _aggregate(cluster, prop, disposition, subject)
        if value is None:
            return None, None
        return (value if capped else [value]), selection

    value, selection = _select(
        cluster,
        prop,
        resolver,
        subject,
        outputs=outputs,
        recency=prop in policy.recency,
    )
    if value is None:
        return None, None
    # SELECT still emits a list where the shape allows one, because the
    # generated models type these as lists and a scalar would fail them.
    wrapped = {"@id": value} if reference else value
    return (wrapped if capped else [wrapped]), selection


def _kept_when_absent(
    superseded: Iterable[Superseded],
    props: frozenset[str],
) -> list[Record]:
    """What superseded records said about `props`, as records still in force.

    A newer answer that no longer lists a contribution does not withdraw it
    (`MergePolicy.kept_when_absent`): each superseded record keeps those values
    under its own graph, so canonical attributes them to the run that saw them
    and no tombstone is written.
    """
    out: list[Record] = []
    for item in superseded:
        carried = {
            prop: value
            for prop, value in item.record.properties.items()
            if prop in props
        }
        if carried:
            out.append(item.record.model_copy(update={"properties": carried}))
    return out


def _properties_in(records: Sequence[Record]) -> list[str]:
    """Every property any record carries, in stable order."""
    seen: dict[str, None] = {}
    for record in records:
        for prop in record.properties:
            seen.setdefault(prop, None)
    return sorted(seen)


def contested_selections(entities: Iterable[MergedEntity]) -> list[Selection]:
    """Only the selections that actually decided something.

    What phase 5 will reify. A single-candidate selection is already attributed
    by its named graph and needs no record — the "derived only" grain.
    """
    return [
        selection
        for entity in entities
        for selection in entity.selections
        if selection.contested
    ]


__all__ = [
    "RULE_AGGREGATED",
    "RULE_AUTHORITY",
    "RULE_FIRST_STABLE",
    "RULE_LATEST_OBSERVATION",
    "RULE_MOST_COMPLETE_SOURCE",
    "RULE_ONLY_CANDIDATE",
    "RULE_TIE",
    "MergedEntity",
    "Selection",
    "contested_selections",
    "merge_cluster",
]
