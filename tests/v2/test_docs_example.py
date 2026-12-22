"""The plain-language example page stays true to the ontology.

`docs/what-gme-tells-you.md` shows a complete `/v2/extract` answer and
promises to explain every canonical field. Both promises rot silently: an
ontology bump can make the example invalid, or add a field the page never
mentions. These tests read the page itself, so there is no second copy of the
example to keep in sync.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from git_metadata_extractor.schema.generated import enumerations
from git_metadata_extractor.schema.generated.canonical import MODELS_BY_TARGET_CLASS
from git_metadata_extractor.schema.generated.provenance import (
    MODELS_BY_TARGET_CLASS as RUN_MODELS,
)
from git_metadata_extractor.validation import Layer, validate_layer

REPO_ROOT = Path(__file__).resolve().parents[2]
PAGE = REPO_ROOT / "docs" / "what-gme-tells-you.md"
ONTOLOGY = REPO_ROOT / "vendor" / "open-pulse-ontology" / "src" / "ontology"
CONTEXT_FILE = (
    REPO_ROOT / "git_metadata_extractor" / "schema" / "generated" / "context.jsonld"
)

#: The page shortens the generated context to this placeholder.
CONTEXT_PLACEHOLDER = '"@context": { … },'

#: How the page spells the number of canonical classes.
NUMBER_WORDS = {10: "ten", 11: "eleven", 12: "twelve"}


def _page() -> str:
    return PAGE.read_text(encoding="utf-8")


def _json_block(title: str) -> str:
    match = re.search(
        rf'```json title="{re.escape(title)}"\n(.*?)\n```',
        _page(),
        re.DOTALL,
    )
    assert match, f"no json block titled {title!r} in {PAGE.name}"
    return match.group(1)


def _example_output() -> dict[str, Any]:
    block = _json_block("output")
    assert block.count(CONTEXT_PLACEHOLDER) == 1
    document = json.loads(block.replace(CONTEXT_PLACEHOLDER, ""))
    context = json.loads(CONTEXT_FILE.read_text(encoding="utf-8"))["@context"]
    return {"@context": context, **document}


def _model_body(node: dict[str, Any], model: Any) -> dict[str, Any]:
    """A JSON-LD node as the generated model expects it: references as IRIs."""

    def flat(value: Any) -> Any:
        if isinstance(value, dict) and set(value) == {"@id"}:
            return value["@id"]
        if isinstance(value, list):
            return [flat(item) for item in value]
        return value

    body = {k: flat(v) for k, v in node.items() if not k.startswith("@")}
    for field in model.model_fields.values():
        value = body.get(field.alias)
        if value is not None and "list[" in str(field.annotation):
            body[field.alias] = value if isinstance(value, list) else [value]
    return body


def _section(target_class: str) -> str:
    """The page section whose heading names `target_class`."""
    page = _page()
    heading = re.search(rf"^### .*\(`{re.escape(target_class)}`\)$", page, re.MULTILINE)
    assert heading, f"no section for {target_class}"
    rest = page[heading.end() :]
    end = re.search(r"^##", rest, re.MULTILINE)
    return rest[: end.start()] if end else rest


@pytest.mark.skipif(
    not ONTOLOGY.is_dir(),
    reason="ontology submodule not checked out (git submodule update --init)",
)
def test_example_output_conforms_to_the_canonical_shapes() -> None:
    result = validate_layer(_example_output(), Layer.CANONICAL)

    assert not result.skipped, result.reason
    assert result.conforms, result.violations


def test_example_nodes_match_the_generated_models() -> None:
    graph = _example_output()["@graph"]

    for node in graph:
        model = MODELS_BY_TARGET_CLASS[node["@type"]]
        model.model_validate(_model_body(node, model))
    # Every kind of thing GME produces appears; Project is documented as not
    # produced yet, and citation counts only with
    # `V2_DESCRIBED_BY_ARTICLES_ENABLED`, which the example run had off.
    assert {node["@type"] for node in graph} == set(MODELS_BY_TARGET_CLASS) - {
        "schema:Project",
        "pulse:CitationCount",
        "pulse:YearlyCitationCount",
    }


def test_example_run_matches_the_generated_models() -> None:
    graph = json.loads(_json_block("extraction_run"))["@graph"]

    assert {node["@type"] for node in graph} == set(RUN_MODELS)
    for node in graph:
        model = RUN_MODELS[node["@type"]]
        model.model_validate(_model_body(node, model))


@pytest.mark.parametrize("target_class", sorted(MODELS_BY_TARGET_CLASS))
def test_every_canonical_field_is_explained(target_class: str) -> None:
    section = _section(target_class)
    fields = {
        f.alias for f in MODELS_BY_TARGET_CLASS[target_class].model_fields.values()
    }

    missing = sorted(field for field in fields if f"`{field}`" not in section)

    assert not missing, f"{target_class} section does not explain {missing}"


def test_the_field_count_matches_the_ontology() -> None:
    total = sum(len(m.model_fields) for m in MODELS_BY_TARGET_CLASS.values())
    kinds = NUMBER_WORDS.get(len(MODELS_BY_TARGET_CLASS))

    assert kinds, "a class was added or removed: update the page and NUMBER_WORDS"
    assert f"{kinds} kinds of things and {total} fields" in _page()


@pytest.mark.parametrize(
    "members",
    [
        enumerations.ACCESS_RIGHT_MEMBERS,
        enumerations.ORGANIZATION_TYPE_MEMBERS,
        enumerations.PLATFORM_MEMBERS,
        enumerations.PUBLICATION_TYPE_MEMBERS,
        enumerations.REPOSITORY_TYPE_MEMBERS,
    ],
    ids=[
        "access-right",
        "organization-type",
        "platform",
        "publication-type",
        "repository-type",
    ],
)
def test_every_code_is_listed(members: frozenset[str]) -> None:
    page = _page()

    assert sorted(m for m in members if f"`{m}`" not in page) == []


def test_the_discipline_count_matches_the_ontology() -> None:
    assert f"list of {len(enumerations.DISCIPLINE_MEMBERS):,}" in _page()
