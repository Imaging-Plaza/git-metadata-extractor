"""Tests for `_select_ror_match` — the rule-based org agent's ROR picker.

The picker used to accept a match on a single shared token, so it bound
`Center for Digital Trust` (C4DT) to "RISM **Digital Center**" and
`Imaging-Plaza` to "Kanazawa Education **Plaza**". It now requires a
*distinctive* (non-generic) shared token; weak matches return None, which
leaves `pulse:ror` null so the agent-backed parent selector decides.
"""

from __future__ import annotations

import pytest

from git_metadata_extractor.agents.rule_based.organization_agent import (
    _select_ror_match,
)


def _ror(name: str, *, ror_id: str, country: str = "CH") -> dict:
    return {
        "id": ror_id,
        "name": name,
        "aliases": [],
        "acronyms": [],
        "labels": [],
        "country": {"country_code": country},
    }


def test_generic_only_overlap_is_rejected() -> None:
    """`Center for Digital Trust` vs `RISM Digital Center` share only the
    generic words 'center' and 'digital' — a coincidental collision."""
    warnings: list[str] = []
    result = _select_ror_match(
        [_ror("RISM Digital Center", ror_id="https://ror.org/01kk1vy78")],
        country_bias=None,
        warnings=warnings,
        ror_query="Center for Digital Trust",
    )
    assert result is None
    assert any("phantom" in w for w in warnings)


@pytest.mark.parametrize(
    ("ror_query", "ror_name"),
    [
        # Production: `Imaging-Plaza` vs `Kanazawa Education Plaza`.
        ("Imaging-Plaza", "Kanazawa Education Plaza"),
        # Each remaining row shares exactly one generic word, so it pins
        # that word's membership in the generic set by behaviour.
        ("Imaging Centre", "Kanazawa Centre"),
        ("Imaging Lab", "Kanazawa Lab"),
        ("Imaging Laboratory", "Kanazawa Laboratory"),
    ],
)
def test_single_generic_token_collision_is_rejected(ror_query: str, ror_name: str) -> None:
    """A match sharing only one generic word with the query is declined."""
    result = _select_ror_match(
        [_ror(ror_name, ror_id="https://ror.org/0412v5t33")],
        country_bias=None,
        warnings=[],
        ror_query=ror_query,
    )
    assert result is None


def test_distinctive_overlap_is_accepted() -> None:
    """A genuine match shares distinctive tokens ('swiss', 'data', 'science')."""
    sdsc = _ror("Swiss Data Science Center", ror_id="https://ror.org/02hdt9m26")
    result = _select_ror_match(
        [sdsc],
        country_bias=None,
        warnings=[],
        ror_query="Swiss Data Science Center",
    )
    assert result is sdsc


def test_country_bias_rescue_still_requires_distinctive_token() -> None:
    """The country-bias path must not 'rescue' a generic-only CH collision —
    this is exactly the C4DT → RISM production bug."""
    non_ch = _ror(
        "Digital Trust Center", ror_id="https://ror.org/04jthgw29", country="US",
    )
    ch_rism = _ror("RISM Digital Center", ror_id="https://ror.org/01kk1vy78")
    result = _select_ror_match(
        [non_ch, ch_rism],
        country_bias="CH",
        warnings=[],
        ror_query="Center for Digital Trust",
    )
    assert result is None


def test_country_bias_accepts_distinctive_ch_match() -> None:
    us_top = _ror(
        "San Diego Supercomputer Center",
        ror_id="https://ror.org/05cvfcr44",
        country="US",
    )
    ch_sdsc = _ror("Swiss Data Science Center", ror_id="https://ror.org/02hdt9m26")
    result = _select_ror_match(
        [us_top, ch_sdsc],
        country_bias="CH",
        warnings=[],
        ror_query="Swiss Data Science Center",
    )
    assert result is ch_sdsc


def _named(name: str, ror_id: str, country: str, *, acronyms: list[str] | None = None) -> dict:
    return {**_ror(name, ror_id=f"https://ror.org/{ror_id}", country=country), "acronyms": acronyms or []}


@pytest.mark.parametrize(
    ("ror_query", "record"),
    [
        # Live ROR search, 16 Dec 2026: the record names only part of the text.
        ("Concordia International University Estonia", _named("Concordia University", "01qxhf360", "US")),
        ("Université Pierre et Marie Curie", _named("Marie Curie", "02aqv1x10", "GB")),
        ("EPFL - SV - PTECH - BIOP", _named("BIOP Institute", "010h7xw27", "DE")),
    ],
)
def test_a_record_that_leaves_words_of_the_text_unexplained_is_rejected(ror_query, record) -> None:
    assert _select_ror_match([record], country_bias=None, warnings=[], ror_query=ror_query) is None


def test_a_later_record_that_names_the_whole_text_is_taken() -> None:
    estonia = _named("Concordia International University Estonia", "03z2pxz48", "EE")
    result = _select_ror_match(
        [_named("Concordia University", "01qxhf360", "US"), estonia],
        country_bias=None,
        warnings=[],
        ror_query="Concordia International University Estonia",
    )
    assert result is estonia


def test_namesakes_are_not_settled_by_the_name() -> None:
    warnings: list[str] = []
    burkina = _named("École Normale Supérieure (Burkina Faso)", "04hvnbd75", "BF")
    burundi = _named("École Normale Supérieure", "0000000b1", "BI")
    assert _select_ror_match(
        [burkina, burundi], country_bias=None, warnings=warnings, ror_query="École Normale Supérieure",
    ) is None
    assert any("equally" in w for w in warnings)
    holders = [
        _named("Delhi Technological University", "01ztcvt22", "IN", acronyms=["DTU"]),
        _named("Technical University of Denmark", "04qtj9h94", "DK", acronyms=["DTU"]),
    ]
    assert _select_ror_match(holders, country_bias=None, warnings=[], ror_query="DTU") is None


def test_the_records_acronym_accounts_for_the_rest_of_the_text() -> None:
    """ORCID writes EPFL as "EPFL - École Polytechnique Fédérale de Lausanne"."""
    epfl = _named("École Polytechnique Fédérale de Lausanne", "02s376052", "CH", acronyms=["EPFL"])
    assert _select_ror_match(
        [epfl], country_bias=None, warnings=[],
        ror_query="EPFL - École Polytechnique Fédérale de Lausanne",
    ) is epfl


def test_a_namesake_that_matches_through_a_label_is_still_a_namesake() -> None:
    abidjan = {
        **_named("École Normale Supérieure d'Abidjan", "04xtpyw05", "CI"),
        "labels": [{"label": "École Normale Supérieure", "iso639": "fr"}],
    }
    burkina = _named("École Normale Supérieure (Burkina Faso)", "04hvnbd75", "BF")
    assert _select_ror_match(
        [abidjan, burkina], country_bias=None, warnings=[], ror_query="École Normale Supérieure",
    ) is None


def test_the_record_whose_name_adds_least_to_the_text_is_taken() -> None:
    foundation = _named("ETH Zurich Foundation", "0000000f1", "CH")
    eth = _named("ETH Zurich", "05a28rw58", "CH")
    assert _select_ror_match(
        [foundation, eth], country_bias=None, warnings=[], ror_query="ETH Zurich",
    ) is eth


@pytest.mark.parametrize(
    ("ror_query", "right", "other"),
    [
        # Live ROR search, 17 Dec 2026: the second record also fits the words.
        (
            "University of Oxford",
            {**_named("University of Oxford", "052gg0110", "GB"), "aliases": ["Oxford University"]},
            {**_named("Oxford Photovoltaics (United Kingdom)", "03nm8n513", "GB"), "aliases": ["Oxford PV"]},
        ),
        (
            "University of Washington",
            {**_named("University of Washington", "00cvxb145", "US"), "acronyms": ["UW"]},
            {**_named("Washington University in St. Louis", "01yc7t268", "US"), "aliases": ["Washington University"]},
        ),
        (
            "Georgia Institute of Technology",
            {**_named("Georgia Institute of Technology", "01zkghx44", "US"), "aliases": ["Georgia Tech"]},
            _named("University of Georgia", "00te3t702", "US"),
        ),
    ],
)
def test_the_record_named_exactly_wins_over_one_that_shares_the_words(ror_query, right, other) -> None:
    assert _select_ror_match([other, right], country_bias=None, warnings=[], ror_query=ror_query) is right


SAVIO = _named("St. Dominic Savio College", "00pxxf756", "IN", acronyms=["SDSC"])
SWISS_SDSC = _named("Swiss Data Science Center", "02hdt9m26", "CH", acronyms=["SDSC"])


@pytest.mark.parametrize("country_bias", [None, "CH"])
@pytest.mark.parametrize(
    ("ror_query", "records"),
    [
        # Live ROR search, 17 Dec 2026: an acronym and a short qualifier.
        ("SDSC-GE", [SAVIO, SWISS_SDSC]),
        ("ENAC-IT", [_named("École Nationale de l'Aviation Civile", "022zdgq74", "FR", acronyms=["ENAC"])]),
    ],
)
def test_a_short_qualifier_after_an_acronym_must_be_accounted_for(ror_query, records, country_bias) -> None:
    assert _select_ror_match(records, country_bias=country_bias, warnings=[], ror_query=ror_query) is None


def test_holders_of_the_acronym_the_text_names_are_equally_close() -> None:
    """A shorter name is no evidence: the text names only the acronym."""
    warnings: list[str] = []
    assert _select_ror_match(
        [SAVIO, SWISS_SDSC], country_bias=None, warnings=warnings, ror_query="SDSC SA",
    ) is None
    assert any("equally" in w for w in warnings)
    assert _select_ror_match(
        [SAVIO, SWISS_SDSC], country_bias="CH", warnings=[], ror_query="SDSC SA",
    ) is SWISS_SDSC


def test_generic_words_of_a_lab_name_still_leave_the_parent() -> None:
    epfl = _named("École Polytechnique Fédérale de Lausanne", "02s376052", "CH", acronyms=["EPFL"])
    assert _select_ror_match(
        [epfl], country_bias=None, warnings=[], ror_query="EPFL Data Science & AI Lab (dlab)",
    ) is epfl
