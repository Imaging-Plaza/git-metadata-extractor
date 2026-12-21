"""Time in the unifier: newer answers replace older ones, newest values win.

Gaps 5 and 6 of the provenance walkthrough. A union never let go of a value a
source stopped asserting, and a contested value was decided by the order the
store returned records, labelled "most-complete-source" either way. These tests
pin the rules that replace both, against hand-built records and outputs, since
the corpus has never produced a second run of one seed with a changed value.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from git_metadata_extractor.unify.cluster import Record
from git_metadata_extractor.unify.history import ANSWERED, OutputInfo, supersede
from git_metadata_extractor.unify.merge import (
    RULE_AUTHORITY,
    RULE_LATEST_OBSERVATION,
    RULE_MOST_COMPLETE_SOURCE,
    RULE_TIE,
)
from git_metadata_extractor.unify.provenance import (
    INVALIDATED_AT,
    INVALIDATED_BY,
    build_statements,
    prune_statement,
    tombstones_for,
)
from git_metadata_extractor.unify.runner import unify_records

SEED = "https://github.com/martibosch/lausanne-heat-islands"
OTHER_SEED = "https://github.com/martibosch/other-repo"
REPO = SEED
PERSON = "https://orcid.org/0000-0002-1825-0097"
INFOSCIENCE_PROFILE = "urn:pulse:profile:infoscience:marti"
GITHUB_PROFILE = "urn:pulse:profile:github:martibosch"
ORG = "https://ror.org/02s376052"
DEC_2 = datetime(2026, 12, 2, 14, 38, tzinfo=timezone.utc)
DEC_7 = datetime(2026, 12, 7, 9, 55, tzinfo=timezone.utc)
PARTIAL = "https://open-pulse.epfl.ch/ontology#PartiallyAnsweredRetrieval"
REFUSED = "https://open-pulse.epfl.ch/ontology#RefusedRetrieval"
OLD_STARS = 20
NEW_STARS = 21


def _output(
    run: str,
    platform: str,
    when: datetime,
    *,
    status: str | None = ANSWERED,
    seed: str = SEED,
) -> OutputInfo:
    slug = platform.rsplit("#", 1)[-1].removeprefix("pulse:").lower()
    return OutputInfo(
        graph=f"urn:pulse:output:{run}:{slug}",
        run=f"urn:pulse:run:{run}",
        platform=platform,
        status=status,
        observed_at=when,
        seeds=frozenset({seed}),
    )


def _record(output: OutputInfo, iri: str, kind: str, **props: Any) -> Record:
    return Record(iri=iri, entity_type=kind, graph=output.graph, properties=dict(props))


def _repo(output: OutputInfo, **props: Any) -> Record:
    return _record(
        output,
        REPO,
        "schema:SoftwareSourceCode",
        **{"pulse:repositoryHandle": ["martibosch/lausanne-heat-islands"], **props},
    )


def _person(output: OutputInfo, **props: Any) -> Record:
    return _record(output, PERSON, "schema:Person", **props)


def _unify(
    records: list[Record],
    outputs: list[OutputInfo],
) -> tuple[dict[str, Any], Any]:
    merged, report = unify_records(records, outputs={o.graph: o for o in outputs})
    return {entity.iri: entity for entity in merged}, report


# --------------------------------------------------------------------------
# withdrawal
# --------------------------------------------------------------------------


def test_a_value_a_newer_answer_no_longer_gives_is_withdrawn() -> None:
    """Infoscience answered on 7 Dec and no longer lists the profile."""
    a = _output("run-a", "pulse:Infoscience", DEC_2)
    b = _output("run-b", "pulse:Infoscience", DEC_7)
    entities, report = _unify(
        [
            _person(
                a,
                **{
                    "pulse:hasProfile": [{"@id": INFOSCIENCE_PROFILE}],
                    "schema:name": ["Martí Bosch"],
                },
            ),
            _person(b, **{"schema:name": ["Martí Bosch"]}),
        ],
        [a, b],
    )

    person = entities[PERSON]
    assert "pulse:hasProfile" not in person.properties
    [withdrawal] = person.withdrawals
    assert (withdrawal.prop, withdrawal.value, withdrawal.is_reference) == (
        "pulse:hasProfile",
        INFOSCIENCE_PROFILE,
        True,
    )
    assert withdrawal.source_graph == a.graph
    assert withdrawal.invalidated_at == DEC_7
    assert withdrawal.invalidated_by == b.run
    assert (report.superseded_records, report.withdrawn) == (1, 1)


def test_a_membership_renamed_through_its_endpoints_is_not_withdrawn() -> None:
    """The older run filed the person under GitHub, the newer under ORCID:
    `jdoe__<org>` and `<orcid>__<org>` are one membership, not a lost one."""
    a = _output("run-a", "pulse:GitHub", DEC_2)
    b = _output("run-b", "pulse:GitHub", DEC_7)
    account = "https://github.com/jdoe"
    entities, report = _unify(
        [
            _record(
                a, account, "schema:Person",
                **{
                    "pulse:hasProfile": [{"@id": GITHUB_PROFILE}],
                    "org:hasMembership": [{"@id": f"{account}__{ORG}"}],
                },
            ),
            _person(
                b,
                **{
                    "pulse:hasProfile": [{"@id": GITHUB_PROFILE}],
                    "org:hasMembership": [{"@id": f"{PERSON}__{ORG}"}],
                },
            ),
        ],
        [a, b],
    )
    person = entities[PERSON]
    assert person.properties["org:hasMembership"] == [{"@id": f"{PERSON}__{ORG}"}]
    assert person.withdrawals == ()
    assert report.withdrawn == 0


def test_a_refused_answer_withdraws_nothing() -> None:
    """The real 7 December run: Infoscience refused, the profile stays."""
    a = _output("run-a", "pulse:Infoscience", DEC_2)
    b = _output("run-b", "pulse:Infoscience", DEC_7, status=REFUSED)
    entities, report = _unify(
        [
            _person(a, **{"pulse:hasProfile": [{"@id": INFOSCIENCE_PROFILE}]}),
            _person(b, **{"schema:name": ["Martí Bosch"]}),
        ],
        [a, b],
    )
    assert entities[PERSON].properties["pulse:hasProfile"] == [
        {"@id": INFOSCIENCE_PROFILE},
    ]
    assert report.withdrawn == 0


def test_a_partial_answer_withdraws_nothing() -> None:
    a = _output("run-a", "pulse:Infoscience", DEC_2)
    b = _output("run-b", "pulse:Infoscience", DEC_7, status=PARTIAL)
    entities, _ = _unify(
        [
            _person(a, **{"pulse:hasProfile": [{"@id": INFOSCIENCE_PROFILE}]}),
            _person(b, **{"schema:name": ["Martí Bosch"]}),
        ],
        [a, b],
    )
    assert "pulse:hasProfile" in entities[PERSON].properties


def test_an_output_from_before_statuses_withdraws_nothing() -> None:
    a = _output("run-a", "pulse:GitHub", DEC_2)
    b = _output("run-b", "pulse:GitHub", DEC_7, status=None)
    entities, _ = _unify(
        [
            _person(a, **{"pulse:hasProfile": [{"@id": GITHUB_PROFILE}]}),
            _person(b, **{"schema:name": ["Martí Bosch"]}),
        ],
        [a, b],
    )
    assert "pulse:hasProfile" in entities[PERSON].properties


def test_a_run_over_another_seed_never_replaces_this_one() -> None:
    """Extracting repository B says nothing about the contributors of A.

    Decision D2 (2026-12-21) keeps this: a contribution another seed's run
    reported stays, whatever a later run over its own repository lists.
    """
    a = _output("run-a", "pulse:GitHub", DEC_2)
    b = _output("run-b", "pulse:GitHub", DEC_7, seed=OTHER_SEED)
    contribution_a = f"{PERSON}__{SEED}"
    entities, report = _unify(
        [
            _person(a, **{"pulse:hasContribution": [{"@id": contribution_a}]}),
            _person(
                b,
                **{"pulse:hasContribution": [{"@id": f"{PERSON}__{OTHER_SEED}"}]},
            ),
        ],
        [a, b],
    )
    held = {ref["@id"] for ref in entities[PERSON].properties["pulse:hasContribution"]}
    assert contribution_a in held
    assert report.superseded_records == 0


def test_a_contribution_a_newer_list_leaves_out_is_kept() -> None:
    """GitHub's contributor list is capped, so dropping off it withdraws nothing.

    The 7 Dec answer still describes the person but no longer lists their
    contribution: they fell past the cut-off. The contribution stays, under the
    graph that reported it, while the person's other values still follow the
    newer answer.
    """
    a = _output("run-a", "pulse:GitHub", DEC_2)
    b = _output("run-b", "pulse:GitHub", DEC_7)
    kept = f"{PERSON}__{SEED}"
    listed = f"{PERSON}__{SEED}-docs"
    entities, report = _unify(
        [
            _person(
                a,
                **{
                    "pulse:hasContribution": [{"@id": kept}, {"@id": listed}],
                    "pulse:hasProfile": [{"@id": GITHUB_PROFILE}],
                },
            ),
            _person(b, **{"pulse:hasContribution": [{"@id": listed}]}),
        ],
        [a, b],
    )

    person = entities[PERSON]
    held = {ref["@id"] for ref in person.properties["pulse:hasContribution"]}
    assert held == {kept, listed}
    assert "pulse:hasProfile" not in person.properties
    assert [w.prop for w in person.withdrawals] == ["pulse:hasProfile"]
    assert (report.superseded_records, report.withdrawn) == (1, 1)


def test_a_contribution_entity_a_newer_list_leaves_out_is_kept() -> None:
    """The contribution itself stays too, not only the person's reference to it.

    `kept_when_absent` guards the property. The `pulse:Contribution` entity is
    kept today only because an entity a source stops describing is never
    withdrawn. Withdrawing such entities (D1 b) must exempt contributions as
    well, or this test fails: canonical would keep a reference to an entity it
    no longer holds.
    """
    a = _output("run-a", "pulse:GitHub", DEC_2)
    b = _output("run-b", "pulse:GitHub", DEC_7)
    kept = f"{PERSON}__{SEED}"
    listed = f"{PERSON}__{SEED}-docs"
    entities, report = _unify(
        [
            _person(
                a,
                **{"pulse:hasContribution": [{"@id": kept}, {"@id": listed}]},
            ),
            _record(
                a,
                kept,
                "pulse:Contribution",
                **{"pulse:contributionTo": [{"@id": REPO}]},
            ),
            _record(
                a,
                listed,
                "pulse:Contribution",
                **{"pulse:contributionTo": [{"@id": REPO}]},
            ),
            _person(b, **{"pulse:hasContribution": [{"@id": listed}]}),
            _record(
                b,
                listed,
                "pulse:Contribution",
                **{"pulse:contributionTo": [{"@id": REPO}]},
            ),
        ],
        [a, b],
    )

    assert {
        ref["@id"] for ref in entities[PERSON].properties["pulse:hasContribution"]
    } == {
        kept,
        listed,
    }
    assert entities[kept].properties["pulse:contributionTo"] == {"@id": REPO}
    assert not entities[kept].withdrawals
    assert report.withdrawn == 0


def test_another_source_saying_it_still_keeps_it() -> None:
    """Withdrawn from Infoscience, still asserted by GitHub: canonical keeps it."""
    a = _output("run-a", "pulse:Infoscience", DEC_2)
    b = _output("run-b", "pulse:Infoscience", DEC_7)
    github = _output("run-b", "pulse:GitHub", DEC_7)
    entities, report = _unify(
        [
            _person(a, **{"schema:name": ["Martí Bosch"]}),
            _person(b, **{"pulse:orcidIdentifier": ["0000-0002-1825-0097"]}),
            _person(github, **{"schema:name": ["Martí Bosch"]}),
        ],
        [a, b, github],
    )
    assert entities[PERSON].properties["schema:name"] == ["Martí Bosch"]
    assert report.withdrawn == 0


def test_an_entity_the_newer_answer_does_not_describe_is_kept() -> None:
    """ "Asked and found nothing" and "never asked" look the same in the substrate."""
    a = _output("run-a", "pulse:Infoscience", DEC_2)
    b = _output("run-b", "pulse:Infoscience", DEC_7)
    entities, report = _unify(
        [_person(a, **{"pulse:hasProfile": [{"@id": INFOSCIENCE_PROFILE}]})],
        [a, b],
    )
    assert "pulse:hasProfile" in entities[PERSON].properties
    assert report.superseded_records == 0


def test_a_newer_running_total_is_not_a_withdrawal() -> None:
    a = _output("run-a", "pulse:GitHub", DEC_2)
    b = _output("run-b", "pulse:GitHub", DEC_7)
    contribution = f"{PERSON}__{REPO}"
    records = [
        _record(
            output,
            contribution,
            "pulse:Contribution",
            **{"pulse:contributionCount": [count]},
        )
        for output, count in ((a, 40), (b, 43))
    ]
    entities, report = _unify(records, [a, b])
    assert entities[contribution].properties["pulse:contributionCount"] == [43]
    assert report.withdrawn == 0


def test_supersession_does_not_depend_on_record_order() -> None:
    a = _output("run-a", "pulse:GitHub", DEC_2)
    b = _output("run-b", "pulse:GitHub", DEC_7)
    old, new = _repo(a), _repo(b)
    outputs = {a.graph: a, b.graph: b}
    assert supersede([old, new], outputs)[0] == [new]
    assert supersede([new, old], outputs)[0] == [new]


def test_a_renamed_reference_is_not_a_withdrawal() -> None:
    """Run A knew the owner as a GitHub URL, run B as its ORCID: one person."""
    github_iri = "https://github.com/martibosch"
    a = _output("run-a", "pulse:GitHub", DEC_2)
    b = _output("run-b", "pulse:GitHub", DEC_7)
    entities, report = _unify(
        [
            _repo(a, **{"schema:author": [{"@id": github_iri}]}),
            _repo(b, **{"schema:author": [{"@id": PERSON}]}),
            _record(
                a,
                github_iri,
                "schema:Person",
                **{"pulse:hasProfile": [{"@id": GITHUB_PROFILE}]},
            ),
            _record(
                b,
                PERSON,
                "schema:Person",
                **{
                    "pulse:hasProfile": [{"@id": GITHUB_PROFILE}],
                    "pulse:orcidIdentifier": ["0000-0002-1825-0097"],
                },
            ),
        ],
        [a, b],
    )
    assert entities[REPO].properties["schema:author"] == [{"@id": PERSON}]
    assert entities[REPO].withdrawals == ()
    assert report.withdrawn == 0


# --------------------------------------------------------------------------
# recency and ties
# --------------------------------------------------------------------------


def test_the_newer_star_count_wins_whatever_the_order() -> None:
    """20 (2 Dec) beat 21 (14 Dec) when the store returned run A first."""
    a = _output("run-a", "pulse:GitHub", DEC_2)
    c = _output("run-c", "pulse:GitHub", DEC_7 + timedelta(days=7), status=PARTIAL)
    for records in (
        [
            _repo(a, **{"pulse:repositoryStars": [OLD_STARS]}),
            _repo(c, **{"pulse:repositoryStars": [NEW_STARS]}),
        ],
        [
            _repo(c, **{"pulse:repositoryStars": [NEW_STARS]}),
            _repo(a, **{"pulse:repositoryStars": [OLD_STARS]}),
        ],
    ):
        entities, _ = _unify(records, [a, c])
        repo = entities[REPO]
        assert repo.properties["pulse:repositoryStars"] == NEW_STARS
        selection = next(
            s for s in repo.selections if s.prop == "pulse:repositoryStars"
        )
        assert selection.rule == RULE_LATEST_OBSERVATION
        assert selection.losers == (OLD_STARS,)
        assert selection.source_graph == c.graph


def test_two_values_at_the_latest_time_are_a_recorded_tie() -> None:
    """Two sources in one run, neither ranked above the other, disagreeing on a name."""
    gitlab = _output("run-b", "pulse:GitLab", DEC_7)
    openalex = _output("run-b", "pulse:OpenAlex", DEC_7)
    winners = set()
    for order in (1, -1):
        records = [
            _person(gitlab, **{"schema:name": ["martibosch"]}),
            _person(openalex, **{"schema:name": ["Martí Bosch"]}),
        ][::order]
        entities, _ = _unify(records, [gitlab, openalex])
        selection = next(
            s for s in entities[PERSON].selections if s.prop == "schema:name"
        )
        assert selection.rule == RULE_TIE
        winners.add(selection.winner)
    assert len(winners) == 1


def test_an_orcid_record_names_a_person_over_a_github_login() -> None:
    """The same disagreement between ORCID and GitHub is no tie: the ORCID
    record is the person's own, whichever order the records come in."""
    github = _output("run-b", "pulse:GitHub", DEC_7)
    orcid = _output("run-b", "pulse:ORCID", DEC_7)
    for order in (1, -1):
        records = [
            _person(github, **{"schema:name": ["martibosch"]}),
            _person(orcid, **{"schema:name": ["Martí Bosch"]}),
        ][::order]
        entities, _ = _unify(records, [github, orcid])
        selection = next(
            s for s in entities[PERSON].selections if s.prop == "schema:name"
        )
        assert selection.rule == RULE_AUTHORITY
        assert selection.winner == "Martí Bosch"


def test_without_times_recency_falls_back_to_completeness() -> None:
    entities, _ = _unify(
        [
            Record(
                iri=PERSON,
                entity_type="schema:Person",
                graph="g1",
                properties={"schema:name": ["jane"]},
            ),
            Record(
                iri=PERSON,
                entity_type="schema:Person",
                graph="g2",
                properties={
                    "schema:name": ["Jane Doe"],
                    "pulse:orcidIdentifier": ["0000-0002-1825-0097"],
                },
            ),
        ],
        [],
    )
    selection = next(s for s in entities[PERSON].selections if s.prop == "schema:name")
    assert (selection.winner, selection.rule) == ("Jane Doe", RULE_MOST_COMPLETE_SOURCE)


def test_equally_complete_records_that_disagree_are_a_tie() -> None:
    """Every repository record scores 1, so store order used to decide."""
    winners = set()
    for order in (1, -1):
        records = [
            Record(
                iri=REPO,
                entity_type="schema:SoftwareSourceCode",
                graph=graph,
                properties={
                    "pulse:repositoryHandle": ["martibosch/lausanne-heat-islands"],
                    "schema:dateCreated": [day],
                },
            )
            for graph, day in (("g1", "2020-01-01"), ("g2", "2020-01-02"))
        ][::order]
        entities, _ = _unify(records, [])
        selection = next(
            s for s in entities[REPO].selections if s.prop == "schema:dateCreated"
        )
        assert selection.rule == RULE_TIE
        winners.add(selection.winner)
    assert winners == {"2020-01-01"}


# --------------------------------------------------------------------------
# tombstones
# --------------------------------------------------------------------------


def test_a_withdrawal_is_written_as_a_tombstone() -> None:
    a = _output("run-a", "pulse:Infoscience", DEC_2)
    b = _output("run-b", "pulse:Infoscience", DEC_7)
    merged, _ = unify_records(
        [
            _person(a, **{"pulse:hasProfile": [{"@id": INFOSCIENCE_PROFILE}]}),
            _person(b, **{"schema:name": ["Martí Bosch"]}),
        ],
        outputs={a.graph: a, b.graph: b},
    )
    tombstones = tombstones_for(merged)
    statements = build_statements(
        [],
        [],
        {},
        now=DEC_7.isoformat(),
        withdrawals=tombstones,
    )
    body = statements[-1]

    assert (
        f"<< <{PERSON}> <https://open-pulse.epfl.ch/ontology#hasProfile> <{INFOSCIENCE_PROFILE}> >>"
        in body
    )
    assert f"<{INVALIDATED_AT}>" in body
    assert f"<{INVALIDATED_BY}> <{b.run}>" in body
    assert f"<{a.graph}>" in body


def test_the_prune_leaves_tombstones_alone() -> None:
    statement = prune_statement("urn:pulse:graph:canonical")
    assert (
        "FILTER NOT EXISTS { GRAPH <urn:pulse:graph:prov> { ?t prov:invalidatedAtTime"
        in statement
    )
