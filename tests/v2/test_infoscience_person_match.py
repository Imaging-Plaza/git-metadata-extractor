"""Infoscience person hits are accepted on ORCID or on one unambiguous full name.

After the ORCID rule, every token of the (multi-token) GitHub display name must
appear in the hit's name, accents and case ignored, and the qualifying hits
must all be the same Infoscience person. The labels below are the Infoscience
labels of people GitHub profiles in a real run resolved to.
"""

# ruff: noqa: SLF001 - the tests exercise the agent's private matcher directly

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from git_metadata_extractor.agents import PersonAgentV2, ProviderSet
from git_metadata_extractor.agents.rule_based import person_agent

pick = person_agent._pick_best_infoscience_match


def _hit(
    name: str,
    uid: str,
    *,
    orcid: str | None = None,
    score: float = 50.0,
) -> dict[str, Any]:
    return {
        "infosciencePersonIdentifier": uid,
        "name": name,
        "orcid": orcid,
        "affiliations": [],
        "profileUrl": f"https://infoscience.epfl.ch/entities/person/{uid}",
        "score": score,
    }


# GitHub display name -> Infoscience label of the same person.
KNOWN = [
    ("Samuel Bancal", "Bancal, Samuel"),
    ("Sofiia Chorna", "Chorna, Sofiia"),
    ("Rémy Dornier", "Dornier, Rémy Jean Daniel"),
    ("Julien Eberle", "Eberle, Julien"),
    ("Martin Josifoski", "Josifoski, Martin"),
    ("Matthias Kellner", "Kellner, Matthias Linus"),
    ("Johannes Kirschner", "Kirschner, Johannes"),
    ("Benjamin Ricaud", "Ricaud, Benjamin"),
    ("Robert West", "West, Robert"),
    ("Jonathan Schmidt", "Schmidt, Jonathan"),
    ("David Shuman", "Shuman, David I."),
]


@pytest.mark.parametrize(("display_name", "label"), KNOWN)
def test_known_people_still_match(display_name: str, label: str) -> None:
    # The person ranked below two namesakes who share only one token.
    surname = label.split(",", maxsplit=1)[0]
    first = display_name.split(maxsplit=1)[0]
    results = [
        _hit(f"{surname}, Anna", "u-1", score=90),
        _hit(f"Other, {first}", "u-2", score=80),
        _hit(label, "u-3", score=10),
    ]
    assert (
        pick(results, candidate_name=display_name)["infosciencePersonIdentifier"]
        == "u-3"
    )


def test_one_shared_token_is_not_enough() -> None:
    assert (
        pick([_hit("Schmidt, Joseph", "u-1")], candidate_name="Jonathan Schmidt")
        is None
    )
    assert pick([_hit("West, Ryan", "u-1")], candidate_name="Robert West") is None


def test_accents_and_case_are_ignored_both_ways() -> None:
    assert pick(
        [_hit("Dornier, Rémy Jean Daniel", "u-1")],
        candidate_name="remy DORNIER",
    )
    assert pick([_hit("Dornier, Remy", "u-1")], candidate_name="Rémy Dornier")


def test_every_display_name_token_must_appear() -> None:
    # A middle name on the GitHub side that Infoscience does not carry.
    assert (
        pick([_hit("West, Robert", "u-1")], candidate_name="Robert James West") is None
    )


def test_two_distinct_people_with_the_name_abstain() -> None:
    results = [_hit("Smith, Alice", "u-1"), _hit("Smith, Alice Marie", "u-2")]
    assert pick(results, candidate_name="Alice Smith") is None


def test_the_same_person_twice_is_not_ambiguous() -> None:
    results = [
        _hit("Smith, Alice", "u-1", score=10),
        _hit("Smith, Alice", "u-1", score=90),
    ]
    assert pick(results, candidate_name="Alice Smith") is results[1]


def test_orcid_rule_comes_first_and_breaks_the_tie() -> None:
    orcid = "0000-0002-1825-0097"
    results = [_hit("Smith, Alice", "u-1"), _hit("Smith, Alice", "u-2", orcid=orcid)]
    assert (
        pick(results, candidate_name="Alice Smith", candidate_orcid=orcid)[
            "infosciencePersonIdentifier"
        ]
        == "u-2"
    )
    # ORCID equality needs no name at all.
    assert pick(results, candidate_name="3C111", candidate_orcid=orcid)


@pytest.mark.parametrize("name", [None, "", "3C111", "gabyx", "Al Al", "A Smith"])
def test_single_token_names_never_match(name: str | None) -> None:
    assert pick([_hit("Smith, Al", "u-1")], candidate_name=name) is None


def test_mock_multi_hit_fixture_picks_the_full_name() -> None:
    results = [
        _hit("Alice Smith", "a", score=98.1),
        _hit("Alain Smith", "b", score=86.7),
        _hit("Anna Maria Smith", "c", score=81.4),
    ]
    assert (
        pick(results, candidate_name="Alice Smith")["infosciencePersonIdentifier"]
        == "a"
    )
    assert (
        pick(results, candidate_name="Maria Smith")["infosciencePersonIdentifier"]
        == "c"
    )
    assert pick(results, candidate_name="Bob Smith") is None


def test_agent_skips_an_ambiguous_name_with_a_warning() -> None:
    async def run() -> Any:
        def search_person(_query: str) -> list[dict[str, Any]]:
            return [
                _hit("West, Robert", "u-1") | {"affiliations": ["EPFL"]},
                _hit("West, Robert", "u-2") | {"affiliations": ["Elsewhere"]},
            ]

        providers = ProviderSet(
            github=SimpleNamespace(
                get_user=lambda username: {"login": username, "name": "Robert West"},
                get_profile_readme=lambda _username, **_kwargs: "",
            ),
            infoscience=SimpleNamespace(search_person=search_person),
        )
        return await PersonAgentV2().run({"username": "west"}, providers)

    result = asyncio.run(run())
    assert result.stats["derivation"]["infoscience_affiliations"] == []
    assert any("unambiguous full-name match" in w for w in result.warnings)
