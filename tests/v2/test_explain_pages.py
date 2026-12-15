"""The explainer pages: what they read, and that extracted text cannot break them.

The data page is built from a purpose-made response so each section has
something to show. The ontology page reads the real prepared ontology, like
`test_ontology_reader.py`, and skips when the submodule is absent.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ONTOLOGY = REPO_ROOT / "vendor" / "open-pulse-ontology" / "src" / "ontology"
sys.path.insert(0, str(REPO_ROOT / "scripts" / "explain"))

import data_page

RUN = "run-1"
REPO = "https://github.com/acme/tool"
PERSON = "https://orcid.org/0000-0002-1825-0097"
HOSTILE = 'Ada </script><script>alert(1)</script> "Lovelace"'


def _response() -> dict:
    person = {
        "@id": PERSON, "@type": "schema:Person", "schema:name": HOSTILE,
        "pulse:hasProfile": [{"@id": "urn:pulse:profile:github:ada"}],
    }
    return {
        "source_url": REPO,
        "detected_type": "repository",
        "source_mode": "direct",
        "output": {
            "@context": {},
            "@graph": [
                {"@id": REPO, "@type": "schema:SoftwareSourceCode", "schema:name": "tool",
                 "schema:author": [{"@id": PERSON}], "schema:license": "https://spdx.org/licenses/MIT"},
                person,
                {"@id": "urn:pulse:profile:github:ada", "@type": "pulse:PlatformProfile",
                 "pulse:platform": "pulse:GitHub", "pulse:platformUsername": ["ada"]},
                {"@id": f"{PERSON}__{REPO}", "@type": "pulse:Contribution",
                 "schema:author": {"@id": PERSON}, "pulse:contributionTo": {"@id": REPO},
                 "pulse:contributionCount": 7},
            ],
            "excluded_entities": [
                {"entity_type": "organization", "entity": {"schema:name": "Ghost Org"},
                 "reason": [{"constraint": "anyOf", "message": "no identifier"}]},
            ],
        },
        "warnings": ["person_agent:ada: partial evidence", "resolve_bio_to_ror: skipped"],
        "stats": {"run_id": RUN, "duration_ms": 1234},
        "extraction_run": {"@graph": [{"@id": f"urn:pulse:run:{RUN}", "@type": "pulse:ExtractionRun"}]},
        "substrate": {"@graph": [
            {"@id": f"urn:pulse:output:{RUN}:github", "@graph": [
                {"@id": PERSON, "@type": "schema:Person", "schema:name": "Ada"},
            ]},
            {"@id": f"urn:pulse:output:{RUN}:orcid", "@graph": [
                {"@id": PERSON, "@type": "schema:Person", "pulse:orcidIdentifier": "0000-0002-1825-0097"},
            ]},
            {"@id": f"urn:pulse:run:{RUN}#meta", "@graph": [
                {"@id": "urn:pulse:snapshot:orcid:1.0", "@type": "pulse:SourceSnapshot",
                 "pulse:platform": "pulse:ORCID", "schema:softwareVersion": "1.0"},
            ]},
        ]},
        "run_report": {
            "status": "cache_hit", "runtime": "rule_based", "source_mode": "direct", "elapsed_ms": 10,
            "stages": [{"name": "context_gather", "phase": "generation", "status": "completed",
                        "elapsed_ms": 3, "changes": {"entities_added": 2}}],
            "validations": [{"name": "shacl_gate", "status": "passed", "violations": 0, "warnings": 0}],
            "retrievals": [{"service": "github.get_repository", "status": "success"}],
            "usage": {"model_calls": 0, "complete": True},
            "limitations": ["Retrieval proves access, not derivation."],
        },
    }


def test_load_response_unwraps_a_job_record(tmp_path: Path) -> None:
    path = tmp_path / "job.json"
    path.write_text(json.dumps({"job_id": "j", "status": "completed", "result": _response()}))
    assert data_page.load_response(path)["source_url"] == REPO


def test_load_response_rejects_the_flat_json_format(tmp_path: Path) -> None:
    path = tmp_path / "flat.json"
    path.write_text(json.dumps({"output": {"repository": {}}}))
    with pytest.raises(data_page.InputError, match="output_format=jsonld"):
        data_page.load_response(path)


def test_data_page_cannot_be_broken_out_of_by_extracted_text() -> None:
    html = data_page.build_page(_response())
    # Exactly the page's own scripts: the graph data block, the shared JS and the graph JS.
    assert len(re.findall(r"<script\b", html)) == 3  # noqa: PLR2004
    assert "<script>alert(1)" not in html
    assert "&lt;/script&gt;" in html  # escaped in the entity table


def test_data_page_explains_every_layer_of_the_response() -> None:
    html = data_page.build_page(_response(), ontology_href="ontology.html")
    graph = json.loads(re.search(r'id="graph-data">(.*?)</script>', html, re.DOTALL).group(1))
    assert {n["id"] for n in graph["nodes"]} >= {REPO, PERSON}
    assert next(n for n in graph["nodes"] if n["id"] == REPO)["root"] is True
    assert {"s": f"{PERSON}__{REPO}", "p": "pulse:contributionTo", "t": REPO} in graph["edges"]
    assert graph["hidden"] == ["pulse:PlatformProfile"]
    assert 'href="ontology.html#shape-canonical-PersonShape"' in html
    # The person is asserted by two sources; each copy lists what that source said.
    assert "Entities asserted by more than one source (1)" in html
    assert "pulse:orcidIdentifier" in html
    assert "served from the pipeline cache" in html
    assert "Ghost Org" in html
    assert "person_agent" in html


@pytest.mark.skipif(not ONTOLOGY.is_dir(), reason="ontology not prepared (scripts/v2/prepare_ontology.py)")
def test_ontology_page_covers_every_canonical_shape() -> None:
    import ontology_page  # noqa: PLC0415
    from ontology_reader import read_shapes  # noqa: PLC0415

    html = ontology_page.build_page("<p>Custom intro</p>")
    for shape in read_shapes(ONTOLOGY / "ontology-shapes-canonical.ttl"):
        assert f'id="shape-canonical-{shape.local_name}"' in html
    assert "<p>Custom intro</p>" in html
    assert len(re.findall(r"<script\b", html)) == 2  # noqa: PLR2004


@pytest.mark.skipif(not ONTOLOGY.is_dir(), reason="ontology not prepared (scripts/v2/prepare_ontology.py)")
def test_published_ontology_page_is_current() -> None:
    """The docs publish a committed copy; it must match the prepared ontology."""
    import ontology_page  # noqa: PLC0415

    pin, _, problem = ontology_page.ontology_status()
    if problem:
        pytest.skip("ontology not prepared (scripts/v2/prepare_ontology.py)")
    if pin == "unknown":
        # The page names the pin, which needs Git metadata the test image lacks.
        pytest.skip("no Git metadata to read the ontology pin")
    assert ontology_page.DOCS_OUT.is_file(), "run `just docs-ontology`"
    current = ontology_page.DOCS_OUT.read_text(encoding="utf-8")
    assert current == ontology_page.build_page(stable=True), (
        "docs/architecture/ontology/index.html is stale: run `just docs-ontology`"
    )
    assert "generated:" not in current


def test_merge_disposition_mirrors_the_unifier() -> None:
    sys.path.insert(0, str(REPO_ROOT / "scripts" / "v2"))
    import ontology_page  # noqa: PLC0415
    from ontology_reader import PropertyConstraint  # noqa: PLC0415

    from git_metadata_extractor.unify.policy import default_policy  # noqa: PLC0415

    raw = ontology_page.read_merge_policy()
    table, per_run = raw["dispositions"], set(raw["per_run_properties"])
    policy = default_policy()
    cases = [
        ("schema:name", None), ("pulse:owns", None), ("schema:author", 1),
        ("pulse:contributionCount", 1), ("pulse:partOfRun", None), ("pulse:platform", 1),
    ]
    for path, max_count in cases:
        prop = PropertyConstraint(path=path, max_count=max_count)
        expected = policy.disposition(path, capped=max_count == 1).value
        assert ontology_page.merge_disposition(prop, table, per_run) == expected, path
