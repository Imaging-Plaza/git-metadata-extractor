"""OpenAlex affiliations become Memberships only when they are a person's own.

OpenAlex often loses the footnote symbols that tie the authors of a paper to
its institutions and gives every author the whole affiliation block. For
10.18653/v1/2023.emnlp-main.674 (epfl-dlab/GCD) every author got "EPFL ♣
Université Grenoble Alpes, CNRS, Grenoble INP, LIG" mapped to five
institutions, and Robert West (EPFL) got four Grenoble Memberships. Each
authorship also carries lines of its own ("CMCS-EPFL …" for West, "GETALP …
(Laboratoire LIG …)" for Peyrard), and those are per person. A line that every
author carries and that names several institutions is the paper's: it goes on
the Article as `schema:sourceOrganization`, never on a person.

The fixtures under `fixtures/providers/openalex/` are trimmed OpenAlex
`/works/doi:` records (author, institutions, affiliations).
"""
# ruff: noqa: SLF001 - the rule lives in the discovery pass's private helpers

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from git_metadata_extractor.agents.llm.refiners.discovery.agent import DiscoveredArticle
from git_metadata_extractor.pipeline.stages import refine_with_llm
from git_metadata_extractor.pipeline.stages.canonical_projection import (
    project_canonical,
)
from git_metadata_extractor.pipeline.stages.jsonld_build import build_jsonld_output
from git_metadata_extractor.pipeline.stages.models import (
    AssembledOutput,
    ReconciledEntities,
)
from git_metadata_extractor.pipeline.stages.output_assembly import assemble_output
from git_metadata_extractor.pipeline.stages.ownership_check import (
    infer_article_source_organization,
)
from git_metadata_extractor.pipeline.stages.prune_dangling_refs import (
    prune_dangling_refs,
)
from git_metadata_extractor.pipeline.stages.reconciliation import (
    reconcile_assembled_identities,
    reconcile_reconciled_identities,
)
from git_metadata_extractor.schema import load_generated_context, load_jsonld_context
from git_metadata_extractor.schema.models.strict import ArticleModel
from git_metadata_extractor.validation.layers import Layer, validate_layer
from git_metadata_extractor.validation.schema_validation import StrictSchemaValidator

FIXTURES = Path(__file__).parent / "fixtures" / "providers" / "openalex"

GCD_DOI = "10.18653/v1/2023.emnlp-main.674"
CELLPOSE_DOI = "10.1038/s41592-020-01018-x"

EPFL = "https://ror.org/02s376052"
GRENOBLE_INP = "https://ror.org/05sbt2524"
CNRS = "https://ror.org/02feahw73"
LIG = "https://ror.org/01c8rcg82"
UGA = "https://ror.org/02rx3b187"
HHMI = "https://ror.org/006w34k90"
JANELIA = "https://ror.org/013sk6x84"
HHMI_ID = "https://openalex.org/I1344073410"
JANELIA_ID = "https://openalex.org/I195573530"

#: The five institutions of the dlab paper's shared affiliation line.
PAPER_BLOCK = (EPFL, GRENOBLE_INP, CNRS, LIG, UGA)

PEYRARD = "https://orcid.org/0000-0003-4782-6603"
WEST = "https://orcid.org/0000-0002-3984-1232"
STRINGER = "https://orcid.org/0000-0002-9229-4100"
MICHAELOS = "https://orcid.org/0000-0002-3050-8388"
PACHITARIU = "https://orcid.org/0000-0001-7106-814X"


def _fixture(doi: str) -> dict[str, Any]:
    name = "work_" + doi.replace("/", "_") + ".json"
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class _Response:
    status_code = 200

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload


@pytest.fixture
def openalex(monkeypatch):
    """Serve `/works/doi:<doi>` from the fixtures."""

    def _get(url: str, **_kwargs: Any) -> _Response:
        return _Response(_fixture(url.split("/works/doi:", 1)[1]))

    monkeypatch.setattr(refine_with_llm.requests, "get", _get)


def _work(doi: str) -> dict[str, Any]:
    work = refine_with_llm._openalex_lookup_doi(doi)
    assert work is not None
    return work


def _rors(institutions: list[dict[str, Any]]) -> list[str]:
    return [i["ror"] for i in institutions]


# ---------------------------------------------------------------------------
# The lookup keeps the per-line attribution
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("openalex")
def test_lookup_keeps_each_authorships_affiliation_lines():
    work = _work(GCD_DOI)
    west = next(a for a in work["authorships"] if a["name"] == "Robert West")
    lines = {
        line["raw_affiliation_string"]: _rors(line["institutions"])
        for line in west["affiliations"]
    }
    assert lines == {
        "EPFL ♣ Université Grenoble Alpes , CNRS , Grenoble INP , LIG": [
            GRENOBLE_INP,
            CNRS,
            LIG,
            EPFL,
            UGA,
        ],
        "CMCS-EPFL - CMCS-EPFL (Switzerland)": [EPFL],
    }
    # The merged list is still there, with every OpenAlex institution id.
    assert len(west["institutions"]) == len(west["institution_ids"]) == len(PAPER_BLOCK)


@pytest.mark.usefixtures("openalex")
def test_dlab_paper_block_is_paper_level_and_own_lines_are_personal():
    work = _work(GCD_DOI)
    own, paper, lines = refine_with_llm._split_openalex_affiliations(
        work["authorships"],
    )
    by_name = {
        a["name"]: _rors(o) for a, o in zip(work["authorships"], own, strict=True)
    }
    assert by_name == {
        "Saibo Geng": [EPFL],
        "Martin Josifoski": [EPFL],
        "Maxime Peyrard": [LIG],  # the GETALP line names LIG only
        "Robert West": [EPFL],
    }
    assert sorted(_rors(paper)) == sorted(PAPER_BLOCK)
    assert lines == ["EPFL ♣ Université Grenoble Alpes , CNRS , Grenoble INP , LIG"]


@pytest.mark.usefixtures("openalex")
def test_lookup_keeps_institution_lineage():
    cellpose = _work(CELLPOSE_DOI)["authorships"][0]["institution_lineage"]
    assert cellpose == {
        HHMI_ID: [HHMI_ID],
        JANELIA_ID: [HHMI_ID, JANELIA_ID],
    }
    west = next(a for a in _work(GCD_DOI)["authorships"] if a["name"] == "Robert West")
    lig = west["institution_lineage"]["https://openalex.org/I4210104430"]
    # Grenoble INP, CNRS and UGA are LIG's ancestors; EPFL is not.
    for ancestor in ("I106785703", "I1294671590", "I899635006"):
        assert f"https://openalex.org/{ancestor}" in lig
    assert "https://openalex.org/I5124864" not in lig


@pytest.mark.usefixtures("openalex")
def test_cellpose_shared_line_on_one_lineage_stays_every_authors_own():
    work = _work(CELLPOSE_DOI)
    own, paper, lines = refine_with_llm._split_openalex_affiliations(
        work["authorships"],
    )
    by_name = {
        a["name"]: _rors(o) for a, o in zip(work["authorships"], own, strict=True)
    }
    # Every author carries "HHMI Janelia Research Campus, Ashburn, VA, USA".
    # It names HHMI and Janelia, but Janelia's lineage contains HHMI: one
    # place, so it is each author's own affiliation, not the paper's.
    assert by_name == {
        "Carsen Stringer": [HHMI, JANELIA],
        "Tim Wang": [HHMI, JANELIA],
        "Michalis Michaelos": [HHMI, JANELIA],
        "Marius Pachitariu": [HHMI, JANELIA],
    }
    assert paper == []
    assert lines == []


def _authorship(
    name: str,
    *lines: tuple[str, list[str]],
    lineage: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    institutions = {
        "I1": {"ror": EPFL, "name": "EPFL", "type": "education", "openalex_id": "I1"},
        "I2": {"ror": CNRS, "name": "CNRS", "type": "government", "openalex_id": "I2"},
        "I3": {"ror": LIG, "name": "LIG", "type": "facility", "openalex_id": "I3"},
    }
    ids = list(dict.fromkeys(i for _text, line_ids in lines for i in line_ids))
    return {
        "name": name,
        "orcid": None,
        "institutions": [institutions[i] for i in ids if i in institutions],
        "institution_ids": ids,
        "institution_lineage": lineage or {},
        "affiliations": [
            {
                "raw_affiliation_string": text,
                "institution_ids": line_ids,
                "institutions": [
                    institutions[i] for i in line_ids if i in institutions
                ],
            }
            for text, line_ids in lines
        ],
    }


def test_shared_line_naming_one_institution_stays_personal():
    authorships = [
        _authorship("A", ("EPFL, Lausanne", ["I1"])),
        _authorship("B", ("  epfl,   LAUSANNE ", ["I1"])),
    ]
    own, paper, lines = refine_with_llm._split_openalex_affiliations(authorships)
    assert [_rors(o) for o in own] == [[EPFL], [EPFL]]
    assert paper == []
    assert lines == []


def test_shared_line_is_matched_ignoring_whitespace_and_case():
    authorships = [
        _authorship("A", ("EPFL ; CNRS", ["I1", "I2"])),
        _authorship("B", ("epfl  ;  cnrs", ["I1", "I2"])),
    ]
    own, paper, _lines = refine_with_llm._split_openalex_affiliations(authorships)
    assert own == [[], []]
    assert _rors(paper) == [EPFL, CNRS]


#: I3 (a lab) lies under I2, which lies under I1; nothing lies under I3.
CHAIN = {"I3": ["I1", "I2", "I3"], "I2": ["I1", "I2"], "I1": ["I1"]}


@pytest.mark.parametrize(
    ("line_ids", "lineage"),
    [
        (["I1", "I2"], {"I2": ["I1", "I2"]}),  # the parent needs no lineage of its own
        (["I1", "I2", "I3"], CHAIN),  # three levels of one place
        (["I3", "I1"], {"I3": ["I1", "I2", "I3"]}),  # a skipped level
    ],
)
def test_shared_line_on_one_lineage_chain_stays_personal(line_ids, lineage):
    authorships = [
        _authorship("A", ("Lab, Dept, Univ", line_ids), lineage=lineage),
        _authorship("B", ("Lab, Dept, Univ", line_ids), lineage=lineage),
    ]
    own, paper, lines = refine_with_llm._split_openalex_affiliations(authorships)
    expected = [i["ror"] for i in authorships[0]["institutions"]]
    assert [_rors(o) for o in own] == [expected, expected]
    assert paper == []
    assert lines == []


@pytest.mark.parametrize(
    "lineage",
    [
        {},  # no lineage at all
        {"I2": ["I2"], "I3": ["I3"]},  # unrelated
        {"I2": ["I1", "I2"], "I3": ["I1", "I3"]},  # siblings under one parent
    ],
)
def test_shared_line_not_on_one_lineage_chain_is_paper_level(lineage):
    authorships = [
        _authorship("A", ("CNRS ; LIG", ["I2", "I3"]), lineage=lineage),
        _authorship("B", ("CNRS ; LIG", ["I2", "I3"]), lineage=lineage),
    ]
    own, paper, _lines = refine_with_llm._split_openalex_affiliations(authorships)
    assert own == [[], []]
    assert _rors(paper) == [CNRS, LIG]


def test_line_not_carried_by_every_author_stays_personal():
    authorships = [
        _authorship("A", ("EPFL ; CNRS", ["I1", "I2"])),
        _authorship("B", ("EPFL ; CNRS", ["I1", "I2"])),
        _authorship("C", ("LIG", ["I3"])),
    ]
    own, paper, _lines = refine_with_llm._split_openalex_affiliations(authorships)
    assert [_rors(o) for o in own] == [[EPFL, CNRS], [EPFL, CNRS], [LIG]]
    assert paper == []


def test_single_author_work_has_no_paper_level_line():
    own, paper, _lines = refine_with_llm._split_openalex_affiliations(
        [_authorship("A", ("EPFL ; CNRS", ["I1", "I2"]))],
    )
    assert [_rors(o) for o in own] == [[EPFL, CNRS]]
    assert paper == []


def test_without_lines_identical_institution_lists_are_paper_level():
    a, b = _authorship("A", ("x", ["I1", "I2"])), _authorship("B", ("y", ["I2", "I1"]))
    a["affiliations"] = b["affiliations"] = []
    own, paper, _lines = refine_with_llm._split_openalex_affiliations([a, b])
    assert own == [[], []]
    assert sorted(_rors(paper)) == sorted([EPFL, CNRS])

    c = _authorship("C", ("z", ["I1"]))
    c["affiliations"] = []
    own, paper, _lines = refine_with_llm._split_openalex_affiliations([a, c])
    assert [_rors(o) for o in own] == [[EPFL, CNRS], [EPFL]]
    assert paper == []


# ---------------------------------------------------------------------------
# The discovered Article, its authors and their Memberships
# ---------------------------------------------------------------------------


def _discover(doi: str) -> tuple[ReconciledEntities, list[str]]:
    """What the discovery pass does with one proposed DOI."""
    proposal = DiscoveredArticle(
        **{"schema:name": "A paper", "schema:identifier": f"doi:{doi}"},
        confidence=0.9,
    )
    article, new_persons, warning = refine_with_llm._materialize_article(
        proposal,
        set(),
        set(),
        {},
    )
    assert warning is None
    reconciled = ReconciledEntities(
        entities={
            "persons": list(new_persons),
            "organizations": [],
            "articles": [article],
        },
    )
    article = reconciled.entities["articles"][0]
    org_bucket = reconciled.entities["organizations"]
    existing_org_ids: set[str] = set()
    warnings = refine_with_llm._add_openalex_source_organizations(
        article,
        org_bucket=org_bucket,
        existing_org_ids=existing_org_ids,
    )
    for person in reconciled.entities["persons"]:
        warnings += refine_with_llm._add_openalex_memberships(
            person,
            reconciled=reconciled,
            org_bucket=org_bucket,
            existing_org_ids=existing_org_ids,
        )
    return reconciled, warnings


def _memberships_of(reconciled: ReconciledEntities, person: str) -> list[str]:
    return sorted(
        m["org:organization"]
        for m in reconciled.memberships
        if m["_person_ref"] == person
    )


def _assemble(reconciled: ReconciledEntities) -> tuple[AssembledOutput, list[str]]:
    reconcile_reconciled_identities(reconciled)
    payloads = [
        (kind, entity)
        for kind, bucket in (
            ("person", reconciled.entities.get("persons", [])),
            ("organization", reconciled.entities.get("organizations", [])),
            ("article", reconciled.entities.get("articles", [])),
        )
        for entity in bucket
    ] + [("membership", m) for m in reconciled.memberships]
    batch = StrictSchemaValidator().validate_batch(payloads)
    assert not batch.invalid_entities, batch.invalid_entities
    assembled = assemble_output(reconciled, batch, root_entity_type="person")
    assembled, warnings = prune_dangling_refs(assembled)
    assembled, inferred = infer_article_source_organization(assembled)
    return assembled, warnings + inferred


@pytest.mark.usefixtures("openalex")
def test_dlab_article_gets_the_paper_block_and_authors_only_their_own():
    reconciled, warnings = _discover(GCD_DOI)
    article = reconciled.entities["articles"][0]
    assert article["schema:author"] == [PEYRARD, WEST]  # the two ORCID-anchored authors
    assert sorted(article["schema:sourceOrganization"]) == sorted(PAPER_BLOCK)
    assert "_openalex_source_organizations" not in article
    assert _memberships_of(reconciled, WEST) == [EPFL]
    assert _memberships_of(reconciled, PEYRARD) == [LIG]
    # Every source organization is in the graph, named from OpenAlex.
    names = {o["id"]: o["schema:name"] for o in reconciled.entities["organizations"]}
    assert names[UGA] == "Université Grenoble Alpes"
    assert set(article["schema:sourceOrganization"]) <= set(names)
    assert any(
        "given for all 4 authors" in w and "no author gets a Membership" in w
        for w in warnings
    ), warnings

    assembled, _warnings = _assemble(reconciled)
    entities = {e["id"]: e for e in assembled.related_entities}
    assert sorted(
        entities[f"https://doi.org/{GCD_DOI}"]["schema:sourceOrganization"],
    ) == sorted(
        [EPFL, GRENOBLE_INP, CNRS, LIG, UGA],
    )
    # Organizations referenced only as source organizations are not orphans.
    assert {GRENOBLE_INP, CNRS, UGA} <= set(entities)

    reconcile_assembled_identities(assembled)
    payload = build_jsonld_output(
        assembled=assembled,
        jsonld_context=load_jsonld_context(),
    )
    nodes = {n["@id"]: n for n in project_canonical(payload["@graph"])["@graph"]}
    article_node = nodes[f"https://doi.org/{GCD_DOI}"]
    assert sorted(
        ref["@id"] for ref in article_node["schema:sourceOrganization"]
    ) == sorted(
        [EPFL, GRENOBLE_INP, CNRS, LIG, UGA],
    )
    for ref in article_node["schema:sourceOrganization"]:
        assert nodes[ref["@id"]]["@type"] == "org:Organization"
        assert nodes[ref["@id"]]["schema:name"] != ref["@id"]


@pytest.mark.usefixtures("openalex")
def test_canonical_source_organizations_conform_to_the_article_shape():
    reconciled, _warnings = _discover(GCD_DOI)
    assembled, _ = _assemble(reconciled)
    reconcile_assembled_identities(assembled)
    payload = build_jsonld_output(
        assembled=assembled,
        jsonld_context=load_jsonld_context(),
    )
    document = {
        "@context": load_generated_context(),
        "@graph": project_canonical(payload["@graph"])["@graph"],
    }
    result = validate_layer(document, Layer.CANONICAL)
    if result.skipped:
        pytest.skip(result.reason)
    assert not [
        v
        for v in result.violations
        if "sourceOrganization" in json.dumps(v, default=str)
    ]


@pytest.mark.usefixtures("openalex")
def test_cellpose_authors_keep_hhmi_and_janelia():
    reconciled, _warnings = _discover(CELLPOSE_DOI)
    article = reconciled.entities["articles"][0]
    assert article["schema:author"] == [STRINGER, MICHAELOS, PACHITARIU]
    assert "schema:sourceOrganization" not in article
    for author in (STRINGER, MICHAELOS, PACHITARIU):
        assert _memberships_of(reconciled, author) == sorted([HHMI, JANELIA])


# ---------------------------------------------------------------------------
# The intermediate contract accepts one or several source organizations
# ---------------------------------------------------------------------------


def _article(source: Any) -> dict[str, Any]:
    doi = f"https://doi.org/{GCD_DOI}"
    return {
        "id": doi,
        "type": "schema:ScholarlyArticle",
        "shacl": "pulse:ArticleShape",
        "identifiers": {
            "schema:identifier": doi,
            "uuid": "ea4d9658-25e9-4bc4-b10d-783b4a060a93",
        },
        "idSource": "schema:identifier",
        "schema:name": "A paper",
        "schema:identifier": doi,
        "schema:datePublished": "2023-01-01",
        "schema:author": [WEST],
        "schema:sourceOrganization": source,
    }


@pytest.mark.parametrize("source", [EPFL, [EPFL, CNRS], None])
def test_strict_article_accepts_one_or_several_source_organizations(source):
    assert StrictSchemaValidator().validate("article", _article(source)).is_valid
    ArticleModel.model_validate(_article(source))


@pytest.mark.parametrize("source", [[], [EPFL, 3]])
def test_strict_article_rejects_empty_or_non_string_source_lists(source):
    assert not StrictSchemaValidator().validate("article", _article(source)).is_valid


def test_prune_drops_source_organizations_that_left_the_graph():
    article = {**_article([EPFL, CNRS]), "schema:author": []}
    org = {"id": EPFL, "type": "org:Organization", "schema:name": "EPFL"}
    assembled = AssembledOutput(root_entity=None, related_entities=[article, org])
    pruned, _warnings = prune_dangling_refs(assembled)
    entities = {e["id"]: e for e in pruned.related_entities}
    assert entities[article["id"]]["schema:sourceOrganization"] == [EPFL]

    single = {**_article(CNRS), "schema:author": []}
    pruned, _warnings = prune_dangling_refs(
        AssembledOutput(root_entity=None, related_entities=[single]),
    )
    assert pruned.related_entities[0]["schema:sourceOrganization"] is None
