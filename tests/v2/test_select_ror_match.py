"""Tests for `_select_ror_match` — the rule-based org agent's ROR picker.

The picker used to accept a match on a single shared token, so it bound
`Center for Digital Trust` (C4DT) to "RISM **Digital Center**" and
`Imaging-Plaza` to "Kanazawa Education **Plaza**". It now requires a
*distinctive* (non-generic) shared token; weak matches return None, which
leaves `pulse:ror` null so the agent-backed parent selector decides.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from git_metadata_extractor.agents.rule_based.organization_agent import (
    _lift_to_namesake_parent,
    _select_ror_match,
)
from git_metadata_extractor.canonicalization.organization_evidence import (
    namesake_parent,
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


# --- one acceptance rule: names across languages, kinds, numbers, branches -----

HEIDELBERG = {
    **_ror("Heidelberg University", ror_id="https://ror.org/038t36y30", country="DE"),
    "aliases": ["University of Heidelberg"],
    "labels": [{"label": "Ruprecht-Karls-Universität Heidelberg"}],
    "types": ["education", "funder"],
}
HEIDELBERG_OHIO = {
    **_ror("Heidelberg University", ror_id="https://ror.org/04rcqnp59", country="US"),
    "aliases": ["Heidelberg College"],
    "types": ["education"],
}
HEIDELBERG_POLAND = {
    **_ror("Heidelberg (Poland)", ror_id="https://ror.org/05xcp0f40", country="PL"),
    "types": ["company"],
}


def test_a_university_named_in_another_language_is_that_university() -> None:
    # The company "Heidelberg (Poland)" was taken for "Universität Heidelberg":
    # it named fewer words than the university, whose name is in English.
    records = [HEIDELBERG, HEIDELBERG_OHIO, HEIDELBERG_POLAND]
    chosen = _select_ror_match(
        records, country_bias=None, warnings=[], ror_query="Universität Heidelberg",
    )
    assert chosen is HEIDELBERG


def test_namesakes_the_text_does_not_tell_apart_stay_unresolved() -> None:
    warnings: list[str] = []
    records = [HEIDELBERG, HEIDELBERG_OHIO]
    assert _select_ror_match(
        records, country_bias=None, warnings=warnings, ror_query="Heidelberg University",
    ) is None
    assert warnings


def test_a_company_is_not_the_university_a_text_names() -> None:
    assert _select_ror_match(
        [HEIDELBERG_POLAND], country_bias=None, warnings=[], ror_query="Universität Heidelberg",
    ) is None


def test_a_numbered_unit_is_not_its_institute() -> None:
    inrae = {
        **_ror(
            "Institut National de Recherche pour l'Agriculture, l'Alimentation et l'Environnement",
            ror_id="https://ror.org/003vg9w96", country="FR",
        ),
        "acronyms": ["INRAE"],
    }
    unit = {
        **_ror("Résistance Induite et Bioprotection des Plantes", ror_id="https://ror.org/00p7v1s94", country="FR"),
        "aliases": ["EA 4707", "INRAE 1488"],
        "acronyms": ["RIBP"],
    }
    assert _select_ror_match([inrae, unit], country_bias=None, warnings=[], ror_query="INRAE") is inrae


def _branch(country: str, ror_id: str, code: str) -> dict:
    return {
        **_ror(f"BASF ({country})", ror_id=ror_id, country=code),
        "types": ["company"],
        "relationships": {
            "parent": {"id": "https://ror.org/01q8f6705", "name": "BASF (Germany)"},
        },
    }


BASF_US = {**_branch("United States", "https://ror.org/002yzpx87", "US"), "aliases": ["BASF SE"]}
BASF_NO = _branch("Norway", "https://ror.org/03ccpe393", "NO")


def test_national_branches_of_one_organisation_are_not_a_tie() -> None:
    chosen = _select_ror_match([BASF_NO, BASF_US], country_bias=None, warnings=[], ror_query="BASF")
    assert chosen is not None
    assert namesake_parent(chosen, "BASF")["id"] == "https://ror.org/01q8f6705"


@pytest.mark.parametrize(
    ("query", "country", "parent"),
    [
        ("BASF SE", None, "https://ror.org/01q8f6705"),
        ("BASF", None, "https://ror.org/01q8f6705"),
        # The text names the branch, or the context already settled its country.
        ("BASF United States", None, None),
        ("BASF", "US", None),
    ],
)
def test_a_branch_lifts_to_its_namesake_parent_unless_named(query, country, parent) -> None:
    found = namesake_parent(BASF_US, query, country=country)
    assert (found or {}).get("id") == parent


def test_a_child_with_another_name_is_not_a_branch() -> None:
    child = {
        **_ror("Augenklinik Heidelberg", ror_id="https://ror.org/005j0cx32", country="DE"),
        "relationships": {"parent": {"id": "https://ror.org/013czdx64", "name": "University Hospital Heidelberg"}},
    }
    assert namesake_parent(child, "Augenklinik Heidelberg") is None


def test_the_agent_takes_the_parent_record_of_a_branch() -> None:
    germany = {**_ror("BASF (Germany)", ror_id="https://ror.org/01q8f6705", country="DE"), "types": ["company"]}
    providers = SimpleNamespace(ror=SimpleNamespace(get_organization=lambda _ror_id: germany))
    warnings: list[str] = []
    record = asyncio.run(_lift_to_namesake_parent(
        BASF_US, providers=providers, ror_query="BASF SE", country=None, warnings=warnings,
    ))
    assert record is germany
    assert "national branch" in warnings[0]


def test_a_branch_whose_website_the_account_gives_is_kept() -> None:
    germany = {
        **_ror("BASF (Germany)", ror_id="https://ror.org/01q8f6705", country="DE"),
        "links": ["https://www.basf.com"],
    }
    us = {**BASF_US, "links": ["https://www.basf.us"]}
    providers = SimpleNamespace(ror=SimpleNamespace(get_organization=lambda _ror_id: germany))
    warnings: list[str] = []
    record = asyncio.run(_lift_to_namesake_parent(
        us, providers=providers, ror_query="BASF", country=None, warnings=warnings,
        homepage="https://basf.us",
    ))
    assert record is us
    assert "kept" in warnings[0]
    # A website the branch shares with its parent does not tell them apart.
    shared = {**BASF_US, "links": ["https://www.basf.com"]}
    record = asyncio.run(_lift_to_namesake_parent(
        shared, providers=providers, ror_query="BASF", country=None, warnings=[],
        homepage="https://www.basf.com",
    ))
    assert record is germany


def test_a_handle_that_only_spells_an_acronym_is_not_the_record() -> None:
    """`@line` (a person's GitHub company) is LINE's GitHub account; ROR's
    LINE is a French education laboratory. The acronym alone is no tie."""
    lab = _named("Laboratoire d'Innovation et Numérique pour l'Éducation", "048z62t22", "FR", acronyms=["LINE"])
    assert _select_ror_match([lab], country_bias=None, warnings=[], ror_query="@line") is None


def test_a_handle_spelling_an_acronym_with_the_records_website_is_the_record() -> None:
    lab = {
        **_named("Laboratoire d'Innovation et Numérique pour l'Éducation", "048z62t22", "FR", acronyms=["LINE"]),
        "links": ["https://line.univ-cotedazur.eu"],
    }
    assert _select_ror_match(
        [lab], country_bias=None, warnings=[], ror_query="@line", homepage="https://line.univ-cotedazur.eu",
    ) is lab


def test_the_same_acronym_as_free_text_still_names_the_record() -> None:
    """Free text is how people write an acronym they mean: "EPFL"."""
    epfl = _named("École Polytechnique Fédérale de Lausanne", "02s376052", "CH", acronyms=["EPFL"])
    assert _select_ror_match([epfl], country_bias=None, warnings=[], ror_query="EPFL") is epfl


AKKA_FRANCE = {
    **_ror("Akka Technologies (France)", ror_id="https://ror.org/02th50f93", country="FR"),
    "types": ["company"],
}
AKKA_ITALY = {
    **_ror("Akka Technologies (Italy)", ror_id="https://ror.org/016mr6c68", country="IT"),
    "types": ["company"],
    "relationships": {"parent": {"id": "https://ror.org/02th50f93", "name": "Akka Technologies (France)"}},
}


def test_branches_of_an_organisation_the_text_does_not_name_stay_unresolved() -> None:
    # A GitHub profile's company "Akka" (the Akka project's company) was taken
    # for the French engineering firm: the text names neither its branches nor
    # the organisation they belong to, only a word of its name.
    warnings: list[str] = []
    found = _select_ror_match([AKKA_ITALY, AKKA_FRANCE], country_bias=None, warnings=warnings, ror_query="Akka")
    assert found is None
    assert warnings


MANA_INSTITUTE = {
    **_ror("Research Center for Materials Nanoarchitectonics", ror_id="https://ror.org/03614j208", country="JP"),
    "aliases": ["International Center for Materials Nanoarchitectonics", "WPI-MANA"],
    "acronyms": ["MANA"],
}
MANA_ASSOCIATION = {
    **_ror("Metabolomics Association of North America", ror_id="https://ror.org/03rrr5t26", country="US"),
    "acronyms": ["MANA"],
}


def test_an_alias_that_spells_an_acronym_does_not_settle_who_holds_it() -> None:
    # "Mana" went to the Japanese institute because one of its aliases is
    # "WPI-MANA"; the American association is MANA as much.
    warnings: list[str] = []
    found = _select_ror_match(
        [MANA_INSTITUTE, MANA_ASSOCIATION], country_bias=None, warnings=warnings, ror_query="Mana",
    )
    assert found is None
    assert warnings


def test_a_name_that_is_an_acronym_elsewhere_does_not_settle_who_it_is() -> None:
    # "ESRI" went to Esri (Canada), the one record whose name is the word;
    # three institutes hold it as their acronym.
    canada = {
        **_ror("Esri (Canada)", ror_id="https://ror.org/0196q0t51", country="CA"),
        "types": ["company"],
        "relationships": {
            "parent": {"id": "https://ror.org/0428exr50", "name": "Environmental Systems Research Institute (United States)"},
        },
    }
    energy = {**_ror("Energy Safety Research Institute", ror_id="https://ror.org/026znxe07", country="GB"), "acronyms": ["ESRI"]}
    social = {**_ror("Economic and Social Research Institute", ror_id="https://ror.org/04q0a4f84", country="IE"), "acronyms": ["ESRI"]}
    assert _select_ror_match([energy, canada, social], country_bias=None, warnings=[], ror_query="ESRI") is None


def test_namesakes_still_part_on_the_words_the_text_spells_out() -> None:
    # The acronyms count as names, and "Universität Heidelberg" still shares
    # more of its words with the German university than with the American.
    found = _select_ror_match(
        [HEIDELBERG_OHIO, HEIDELBERG], country_bias=None, warnings=[], ror_query="Universität Heidelberg",
    )
    assert found is HEIDELBERG


def test_a_brand_written_as_one_word_does_not_spell_an_acronym_inside_it() -> None:
    # "VirtusLab" (the Kraków software company) went to the Inria facility
    # VIRTUS: the acronym is half of a word the text writes as one.
    virtus = {
        **_ror("VIRTUS: Nous, virtuels", ror_id="https://ror.org/03p28de55", country="FR"),
        "acronyms": ["VIRTUS"],
        "labels": [{"label": "VIRTUS: The VIrtual Us", "iso639": "en"}],
    }
    assert _select_ror_match([virtus], country_bias=None, warnings=[], ror_query="VirtusLab") is None
    assert _select_ror_match([virtus], country_bias=None, warnings=[], ror_query="VIRTUS") is virtus


def test_a_generic_word_joined_to_a_name_is_part_of_it() -> None:
    # "Protocol Labs" (@protocol) went to the publisher Bio-protocol: with
    # "bio" set aside as generic, "protocol" was all that was left of its name.
    bio_protocol = {
        **_ror("Bio-protocol (United States)", ror_id="https://ror.org/04pvg6f08", country="US"),
        "aliases": ["Bio-protocol"],
        "types": ["company"],
    }
    for query in ("Protocol Labs", "@protocol"):
        assert _select_ror_match([bio_protocol], country_bias=None, warnings=[], ror_query=query) is None
    assert _select_ror_match([bio_protocol], country_bias=None, warnings=[], ror_query="Bio-protocol") is bio_protocol
    # The compound is still found however the text joins it.
    bio_rad = _ror("Bio-Rad Laboratories (United States)", ror_id="https://ror.org/03mnd8w66", country="US")
    for query in ("Bio-Rad", "BioRad", "Bio Rad Laboratories"):
        assert _select_ror_match([bio_rad], country_bias=None, warnings=[], ror_query=query) is bio_rad


NATIONAL_LIBRARY_PH = {
    **_ror("National Library of the Philippines", ror_id="https://ror.org/0018qct18", country="PH"),
    "acronyms": ["NLP"],
}


def test_an_epfl_unit_is_not_looked_for_abroad() -> None:
    # Mete Ismayilzada's Infoscience unit "NLP" (EPFL's NLP lab) took the
    # National Library of the Philippines on its acronym.
    warnings: list[str] = []
    found = _select_ror_match(
        [NATIONAL_LIBRARY_PH], country_bias="CH", warnings=warnings, ror_query="NLP", local_only=True,
    )
    assert found is None
    assert any("cannot be it" in warning for warning in warnings)
    # A Swiss record is still found.
    epfl = {**_ror("École Polytechnique Fédérale de Lausanne", ror_id="https://ror.org/02s376052"), "acronyms": ["EPFL"]}
    assert _select_ror_match([epfl], country_bias="CH", warnings=[], ror_query="EPFL", local_only=True) is epfl
