"""A model may name an account only when a source ties the name to it.

The case behind this rule: `dldou` has no GitHub display name, and the person
refiner named it "Dongdong Chen" because the handle resembled an author of the
repository's CITATION.cff. Nothing in the file connects that author to `dldou`.
"""

from __future__ import annotations

# The refiner stub keeps the production signature.
# ruff: noqa: ARG002
import asyncio

import pytest

from git_metadata_extractor.pipeline.stages import refine_with_llm as stage
from git_metadata_extractor.pipeline.stages.models import ReconciledEntities
from git_metadata_extractor.pipeline.stages.person_name_evidence import (
    name_tied_to_account,
    person_accounts,
)

CFF_WITHOUT_LINK = """\
cff-version: 1.2.0
title: deepinv
authors:
  - family-names: Chen
    given-names: Dongdong
    affiliation: Heriot-Watt University
  - family-names: Tachella
    given-names: Julian
    orcid: https://orcid.org/0000-0003-3878-9142
"""

CFF_WITH_LINK = """\
authors:
  - family-names: Chen
    given-names: Dongdong
    website: https://github.com/dldou
  - family-names: Tachella
    given-names: Julian
"""


@pytest.mark.parametrize(
    ("name", "accounts", "texts", "expected"),
    [
        # The handle resembles the name; no entry says they are one person.
        ("Dongdong Chen", ["dldou"], [CFF_WITHOUT_LINK], False),
        # A CFF entry that names the account.
        ("Dongdong Chen", ["dldou"], [CFF_WITH_LINK], True),
        # A name from one entry, the account from another, ties nothing.
        ("Julian Chen", ["dldou"], [CFF_WITH_LINK], False),
        # A README line naming both.
        ("Ada Lovelace", ["ada-l"], ["Maintainers: Ada Lovelace (@ada-l)"], True),
        # An ORCID iD the entity holds, in the same entry.
        ("Julian Tachella", ["0000-0003-3878-9142"], [CFF_WITHOUT_LINK], True),
        # A login that is one of the name's own words is no link...
        ("Dongdong Chen", ["chen"], [CFF_WITHOUT_LINK], False),
        # ...unless the entry states it besides the name.
        ("Ada Lovelace", ["ada"], ["Maintainer: Ada Lovelace (@ada)"], True),
        # A login inside a longer word is not the login.
        ("Ada Lovelace", ["ada"], ["Ada Lovelace, see adastra.org"], False),
    ],
)
def test_a_name_needs_one_entry_stating_it_with_the_account(name, accounts, texts, expected):
    assert name_tied_to_account(name, accounts, texts) is expected


def test_a_commit_the_account_authored_under_the_name_ties_it():
    assert name_tied_to_account("Dongdong Chen", ["dldou"], [], authored_as={"dongdong chen"})
    assert not name_tied_to_account("Dongdong Chen", ["dldou"], [], authored_as={"dldou"})


def test_accounts_are_read_off_the_identifiers_a_person_holds():
    person = {
        "id": "https://github.com/DlDou",
        "pulse:orcidIdentifier": ["https://orcid.org/0000-0003-3878-914x"],
        "schema:email": "dd@example.org",
    }
    assert person_accounts(person) == ["dldou", "0000-0003-3878-914x", "dd@example.org"]


class Refiner:
    def __init__(self, name):
        self.name = name

    async def run(self, *, refiner_input, **kwargs):
        return {"schema:name": self.name}


def _refine(cff, contributions=()):
    reconciled = ReconciledEntities(
        entities={"persons": [{"id": "https://github.com/dldou", "schema:name": "dldou"}]},
        contributions=list(contributions),
    )
    context = {"repository": {"aux_files": {"CITATION.cff": cff}}} if cff else {}
    return asyncio.run(stage.run_refine_with_llm_stage(
        reconciled=reconciled, gathered_context=context, person_refiner=Refiner("Dongdong Chen"),
    ))


def test_the_refiner_cannot_name_an_account_after_a_lookalike_author(monkeypatch):
    monkeypatch.delenv("V2_HYBRID_EXTENDED_ENABLED", raising=False)
    result = _refine(CFF_WITHOUT_LINK)
    assert result.reconciled.entities["persons"][0]["schema:name"] == "dldou"
    assert any("dropped person name 'Dongdong Chen'" in w for w in result.warnings)


def test_the_refiner_names_an_account_its_citation_entry_links(monkeypatch):
    monkeypatch.delenv("V2_HYBRID_EXTENDED_ENABLED", raising=False)
    result = _refine(CFF_WITH_LINK)
    assert result.reconciled.entities["persons"][0]["schema:name"] == "Dongdong Chen"


def test_the_refiner_names_an_account_after_its_commit_author_name(monkeypatch):
    monkeypatch.delenv("V2_HYBRID_EXTENDED_ENABLED", raising=False)
    result = _refine(None, contributions=[{
        "id": "https://github.com/dldou__https://github.com/acme/tool",
        "schema:author": "https://github.com/dldou",
        "pulse:gitAuthorName": "Dongdong Chen",
    }])
    assert result.reconciled.entities["persons"][0]["schema:name"] == "Dongdong Chen"


def test_a_name_that_re_spaces_one_the_account_has_is_that_name():
    assert name_tied_to_account("Maxime Song", ["maximesongidris"], [], known_as=["MaximeSONG"])
    assert name_tied_to_account("Maxime Song", ["maximesongidris"], [], authored_as={"maximesong"})
    assert not name_tied_to_account("Maxime Sung", ["maximesongidris"], [], known_as=["MaximeSONG"])


def test_a_login_standing_in_for_a_name_is_not_a_name_to_re_space():
    person = {"id": "https://github.com/mathurinm", "schema:name": "mathurinm"}
    patch, warnings = stage._gate_person_name_patch(
        person=person, patch={"schema:name": "Mathurin M"}, name_sources=stage._NameSources(),
    )
    assert "schema:name" not in patch
    assert warnings


def test_the_refiner_may_re_space_the_display_name():
    person = {"id": "https://github.com/maximesongidris", "schema:name": "MaximeSONG"}
    patch, warnings = stage._gate_person_name_patch(
        person=person, patch={"schema:name": "Maxime Song"}, name_sources=stage._NameSources(),
    )
    assert patch == {"schema:name": "Maxime Song"}
    assert not warnings
