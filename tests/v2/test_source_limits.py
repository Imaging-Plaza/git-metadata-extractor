"""What the sources say is kept as they say it.

Each test pins a limitation of a source that the extractor reports rather than
repairs (triage B13 to B17, 19 Dec 2026). They look like bugs in the output, and
each has a tempting fix that would make data up: closing an ORCID employment
nobody closed, giving a GitHub affiliation dates GitHub never had, correcting a
registry's spelling, naming an account after a person it resembles. A change
that makes one of these tests fail is making something up; it needs a source.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy

from git_metadata_extractor.agents import MembershipAgentV2, ProviderSet
from git_metadata_extractor.pipeline.stages.person_name_evidence import (
    name_tied_to_account,
)
from git_metadata_extractor.pipeline.stages.reconciliation import self_declared_company
from git_metadata_extractor.pipeline.stages.resolve_company_to_ror import (
    _build_membership,
)
from git_metadata_extractor.providers.mock_github import MockGitHubProvider
from git_metadata_extractor.unify.cluster import Record
from git_metadata_extractor.unify.runner import unify_records

EPFL = "https://ror.org/02s376052"


def _orcid_context(end_date: str | None) -> dict:
    return {
        "known_persons": [
            {
                "id": "https://orcid.org/0000-0002-1825-0097",
                "schema:name": "Alice Example",
                "affiliations": ["EPFL"],
                "orcid_affiliations": [
                    {"organization": "EPFL", "role": "PhD Student", "start_date": "2018-09-01", "end_date": end_date},
                ],
            },
        ],
        "known_organizations": [{"id": EPFL, "schema:name": "EPFL"}],
    }


def test_b13_an_orcid_employment_nobody_closed_stays_open() -> None:
    """A stale ORCID record still lists a PhD that ended years ago. The record
    is the person's own; the extractor does not close it for them."""
    result = asyncio.run(MembershipAgentV2().run(deepcopy(_orcid_context(None)), ProviderSet(github=MockGitHubProvider())))
    (membership,) = [m for m in result.stats["memberships"] if m["org:organization"] == EPFL]
    assert membership["time:hasBeginning"] == "2018-09-01"
    assert membership["time:hasEnd"] is None


def test_b14_a_self_declared_company_is_the_persons_declaration() -> None:
    """GitHub `company: More & Different` is what the person says, kept as that
    with no ROR record behind it, neither dropped nor matched to a namesake."""
    person = {"id": "https://github.com/someone", "_company": "More & Different"}
    organization = {"id": "urn:pulse:org:more-and-different", "schema:name": "More & Different"}
    assert self_declared_company(person, organization) == "More & Different"
    assert self_declared_company(person, {"id": "x", "schema:name": "Different Inc."}) is None


def test_b16_an_account_is_not_named_after_a_person_it_resembles() -> None:
    """A GitHub profile with no display name has only its login. A model that
    reads `dldou` as "Dongdong Chen" is guessing; only a commit or an entry
    stating the name with the account names it."""
    assert not name_tied_to_account("Dongdong Chen", ["dldou"], ["Dongdong Chen, EPFL"])
    merged, _ = unify_records(
        [Record(
            iri="https://github.com/dldou",
            entity_type="schema:Person",
            graph="urn:pulse:output:run-a:github",
            properties={"schema:name": ["dldou"]},
        )],
    )
    assert merged[0].properties["schema:name"] == ["dldou"]


def test_b17_a_github_affiliation_has_no_dates_or_role() -> None:
    """GitHub's `company` is a current, undated declaration: a membership read
    from it carries no role and no dates, not the repository's or the commits'."""
    membership = _build_membership(
        person_id="https://github.com/someone", org_id=EPFL, source="github_profile_company",
    )
    assert membership["org:role"] is None
    assert membership["time:hasBeginning"] is None
    assert membership["time:hasEnd"] is None


# B15 (a registry's own spelling, "Visual lntelligence for Transportation") is
# pinned where the name is chosen: tests/v2/test_identity_rules.py,
# test_an_infoscience_unit_takes_its_infoscience_name.
