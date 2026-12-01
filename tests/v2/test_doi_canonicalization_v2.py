"""Pin DOI normalization owned by the extraction API contract."""

from __future__ import annotations

import pytest

from git_metadata_extractor.canonicalization import doi_iri, parse_doi


def test_v2_alias_round_trips_on_canonical_input():
    assert doi_iri("10.5281/zenodo.123") == "https://doi.org/10.5281/zenodo.123"
    assert parse_doi("https://doi.org/10.5281/zenodo.123") == "10.5281/zenodo.123"


@pytest.mark.parametrize("resolver", [
    "http://doi.org/", "https://dx.doi.org/", "HTTP://DX.DOI.ORG/", "Https://Doi.Org/",
])
def test_v2_alias_handles_doi_resolver_urls(resolver):
    url = f"{resolver}10.1234/Paper.A"
    assert doi_iri(url) == "https://doi.org/10.1234/Paper.A"
    assert parse_doi(url) == "10.1234/Paper.A"


def test_v2_alias_handles_doi_scheme_prefix():
    assert doi_iri("doi:10.1234/abc") == "https://doi.org/10.1234/abc"


def test_v2_alias_returns_none_on_garbage():
    assert doi_iri(None) is None
    assert doi_iri("") is None
