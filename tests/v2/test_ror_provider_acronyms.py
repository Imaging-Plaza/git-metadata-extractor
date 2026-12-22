"""The ROR v2 API lists acronyms among an organisation's names."""

from git_metadata_extractor.providers.ror_provider import _normalize_ror_organization


def test_acronyms_are_read_from_the_names_list() -> None:
    record = _normalize_ror_organization(
        {
            "id": "https://ror.org/02s376052",
            "names": [
                {"value": "École Polytechnique Fédérale de Lausanne", "types": ["ror_display", "label"]},
                {"value": "EPFL", "types": ["acronym"]},
                {"value": "EPF Lausanne", "types": ["alias"]},
            ],
        },
    )
    assert record["acronyms"] == ["EPFL"]
    assert record["aliases"] == ["EPF Lausanne"]
