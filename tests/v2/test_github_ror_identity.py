"""Is a GitHub organization the ROR organization it was matched to, or a unit
of it? Cases from the 2026-12-17 night run (`github_ror_identity`).

ROR records are cut down to the names and websites the registry gives; the
GitHub values are the organizations' public profiles.
"""

from __future__ import annotations

import pytest

from git_metadata_extractor.canonicalization.github_ror_identity import (
    SAME,
    UNIT,
    UNRELATED,
    classify_github_organization,
    ror_names,
    ror_names_from_record,
    ror_record_snapshot,
)

EPFL = {
    "id": "https://ror.org/02s376052",
    "name": "École Polytechnique Fédérale de Lausanne",
    "aliases": ["EPF Lausanne", "Swiss Federal Institute of Technology in Lausanne"],
    "acronyms": ["EPFL"],
    "labels": [
        {"label": "Swiss Federal Institute of Technology in Lausanne", "iso639": "en"}
    ],
    "links": ["https://www.epfl.ch/", "https://epfl.ch"],
    "types": ["education", "funder"],
}
SDSC = {
    "id": "https://ror.org/02hdt9m26",
    "name": "Swiss Data Science Center",
    "acronyms": ["SDSC"],
    "links": ["https://datascience.ch/"],
}
IDIAP = {
    "name": "Idiap Research Institute",
    "aliases": ["Institut d'intelligence artificielle perceptive"],
    "acronyms": ["Institut de recherche Idiap"],
    "links": ["https://www.idiap.ch/"],
}
UNIGE = {
    "name": "University of Geneva",
    "aliases": ["Schola Genevensis"],
    "acronyms": ["UNIGE"],
    "links": ["https://www.unige.ch/"],
}
BT_IMAGING = {
    "name": "BT Imaging (Australia)",
    "labels": [{"label": "BT Imaging"}],
    "links": ["https://www.btimaging.com"],
}
METEOSWISS = {
    "name": "Federal Office of Meteorology and Climatology MeteoSwiss",
    "aliases": ["MeteoSwiss", "Swiss Meteorological Institute"],
    "links": ["https://www.meteoswiss.admin.ch"],
}
CSCS = {
    "name": "CSCS - Swiss National Supercomputing Centre",
    "aliases": [
        "Swiss National Supercomputing Center",
        "Swiss National Supercomputing Centre",
    ],
    "acronyms": ["CSCS"],
    "links": ["https://www.cscs.ch"],
}
GATECH = {
    "name": "Georgia Institute of Technology",
    "aliases": ["Georgia Tech"],
    "acronyms": ["GT"],
    "links": ["https://www.gatech.edu"],
}
PLANET = {
    "name": "Planet Labs PBC (United States)",
    "aliases": ["Planet", "Planet Labs, Inc."],
    "acronyms": ["PL"],
    "links": ["https://www.planet.com"],
}


@pytest.mark.parametrize(
    ("handle", "display_name", "description", "website", "record", "expected"),
    [
        # Labs and schools whose GitHub name carries the parent's acronym.
        (
            "epfl-dlab",
            "EPFL Data Science & AI Lab (dlab)",
            None,
            "dlab.epfl.ch",
            EPFL,
            UNIT,
        ),
        (
            "EPFL-LCSB",
            "LCSB@EPFL",
            "Laboratory of Computational Systems Biotechnology",
            "lcsb.epfl.ch",
            EPFL,
            UNIT,
        ),
        ("epfl-lts2", "EPFL LTS2", None, "https://lts2.epfl.ch", EPFL, UNIT),
        (
            "EPFL-ENAC",
            "EPFL ENAC",
            "EPFL, School of Architecture, Civil and Environmental Engineering",
            "enac.epfl.ch",
            EPFL,
            UNIT,
        ),
        ("GeoEnergyLab-EPFL", None, None, None, EPFL, UNIT),
        # A team named after its centre plus more.
        (
            "sdsc-ordes",
            "Swiss Data Science Center - ORD",
            "Open Research Data (ORD) Engagement & Services team at the Swiss Data Science Center.",
            "https://www.datascience.ch",
            SDSC,
            UNIT,
        ),
        # Units recognised by a subdomain of the parent's website only.
        (
            "BIOP",
            "BioImaging And Optics Platform (BIOP)",
            None,
            "https://biop.epfl.ch",
            EPFL,
            UNIT,
        ),
        (
            "lab-cosmo",
            "Laboratory of Computational Science and Modeling",
            None,
            "http://cosmo.epfl.ch",
            EPFL,
            UNIT,
        ),
        # A department named after its university, with or without a profile.
        (
            "unige-biochem",
            "University of Geneva - Biochemistry Department",
            "Publicly available code from the Department of Biochemistry at UNIGE",
            "https://www.unige.ch/sciences/biochimie/",
            UNIGE,
            UNIT,
        ),
        ("unige-biochem", None, None, None, UNIGE, UNIT),
        # The organization's own GitHub account.
        (
            "SwissDataScienceCenter",
            "Swiss Data Science Center",
            "An ETH Domain initiative for accelerating the adoption of data science",
            "https://www.datascience.ch/",
            SDSC,
            SAME,
        ),
        ("swissdatasciencecenter", None, None, None, SDSC, SAME),
        # An acronym alone is not identity: "LINE" is a Japanese company on
        # GitHub and a French laboratory in ROR.
        ("epfl", None, None, None, EPFL, UNRELATED),
        ("epfl", None, None, "https://www.epfl.ch", EPFL, SAME),
        ("epfl", "EPFL", None, "https://www.epfl.ch", EPFL, SAME),
        ("idiap", None, None, None, IDIAP, SAME),
        (
            "idiap",
            "Idiap Research Institute",
            None,
            "https://www.idiap.ch",
            IDIAP,
            SAME,
        ),
        (
            "meteoswiss",
            "MeteoSwiss",
            None,
            "https://www.meteoswiss.admin.ch",
            METEOSWISS,
            SAME,
        ),
        (
            "eth-cscs",
            "Swiss National Supercomputing Center (CSCS)",
            None,
            "https://www.cscs.ch",
            CSCS,
            SAME,
        ),
        ("gatech", "Georgia Institute of Technology", None, None, GATECH, SAME),
        ("planetlabs", "Planet Labs", None, "https://www.planet.com", PLANET, SAME),
        # A namesake: "Imaging Plaza" found "BT Imaging (Australia)".
        ("Imaging-Plaza", "Imaging Plaza", None, None, BT_IMAGING, UNRELATED),
    ],
)
def test_github_organization_relation(
    handle, display_name, description, website, record, expected
):
    relation = classify_github_organization(
        handle=handle,
        display_name=display_name,
        description=description,
        website=website,
        ror=ror_names_from_record(record),
    )
    assert relation.kind == expected, relation.reason
    assert relation.reason


def test_a_website_alone_does_not_make_a_github_organization_its_parent():
    # Sharing the parent's website is evidence of belonging, not of identity.
    relation = classify_github_organization(
        handle="ord-team",
        display_name="ORD Engagement",
        website="https://datascience.ch",
        ror=ror_names_from_record(SDSC),
    )
    assert relation.kind == UNIT


def test_an_acronym_with_a_conflicting_website_is_not_the_organization():
    # "EPFL" on GitHub with someone else's website is not proven to be EPFL.
    relation = classify_github_organization(
        handle="epfl",
        display_name="EPFL",
        website="https://example.org",
        ror=ror_names_from_record(EPFL),
    )
    assert relation.kind != SAME


def test_excluded_search_text_is_not_a_registry_name():
    # The org agent lists the text it searched with among the aliases; that
    # text must not make the GitHub organization equal to the record.
    names = ror_names(
        names=[
            "École Polytechnique Fédérale de Lausanne",
            "EPFL Data Science & AI Lab (dlab)",
        ],
        acronyms=["EPFL"],
        exclude=["epfl-dlab", "EPFL Data Science & AI Lab (dlab)"],
    )
    relation = classify_github_organization(
        handle="epfl-dlab",
        display_name="EPFL Data Science & AI Lab (dlab)",
        ror=names,
    )
    assert relation.kind == UNIT
    # Acronyms are never excluded: github.com/epfl, at EPFL's website, is EPFL.
    names = ror_names(
        names=["École Polytechnique Fédérale de Lausanne"],
        acronyms=["EPFL"],
        links=["https://www.epfl.ch"],
        exclude=["epfl"],
    )
    relation = classify_github_organization(handle="epfl", website="https://epfl.ch", ror=names)
    assert relation.kind == SAME


LINE_LAB = ror_names(
    names=["Laboratoire d'Innovation et Numérique pour l'Éducation"],
    acronyms=["LINE"],
    country="France",
)


@pytest.mark.parametrize(
    ("location", "description", "expected"),
    [
        # github.com/line is LINE Corporation in Tokyo: nothing but the acronym.
        ("Tokyo, Japan", "LINE's open source projects", UNRELATED),
        (None, None, UNRELATED),
        # A location in the record's country, or a description that spells out
        # its name, is the second signal.
        ("Nice, France", None, SAME),
        (None, "Laboratoire d'Innovation et Numérique pour l'Éducation", SAME),
    ],
)
def test_an_acronym_needs_a_second_signal(location, description, expected):
    relation = classify_github_organization(
        handle="line", display_name="LINE", description=description,
        location=location, ror=LINE_LAB,
    )
    assert relation.kind == expected, relation.reason


def test_a_conflicting_website_outweighs_a_location_in_the_country():
    lab = ror_names(
        names=["Laboratoire d'Innovation et Numérique pour l'Éducation"],
        acronyms=["LINE"],
        links=["https://line.univ-cotedazur.eu"],
        country="France",
    )
    relation = classify_github_organization(
        handle="line", display_name="LINE", website="https://linecorp.example.com",
        location="Paris, France", ror=lab,
    )
    assert relation.kind != SAME, relation.reason


def test_record_snapshot_keeps_identity_names_and_websites():
    snapshot = ror_record_snapshot(
        {**EPFL, "external_ids": {"grid": "grid.5333.6"}, "status": None}
    )
    assert snapshot["id"] == EPFL["id"]
    assert snapshot["acronyms"] == ["EPFL"]
    assert "external_ids" not in snapshot
    assert "status" not in snapshot
