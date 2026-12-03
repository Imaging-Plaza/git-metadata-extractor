"""Strict-validation warnings name what failed without dumping the entity.

Over 100 repositories (2026-12-02) placeholder organizations made from
free-text employer strings ("AMAZON JP") were excluded 57 times, each with two
warnings quoting the whole entity and every branch of the identity rule, and
the exclusion named the organization only by a UUID.
"""

from __future__ import annotations

import uuid

from git_metadata_extractor.pipeline.stages.output_assembly import assemble_output
from git_metadata_extractor.pipeline.stages.reconciliation import reconcile_entities
from git_metadata_extractor.validation.schema_validation import StrictSchemaValidator

PLACEHOLDER = str(uuid.uuid4())


def _placeholder() -> dict:
    return {
        "id": PLACEHOLDER,
        "type": "org:Organization",
        "shacl": "pulse:OrganizationShape",
        "identifiers": {"uuid": str(uuid.uuid4())},
        "idSource": "uuid",
        "schema:name": "AMAZON JP",
    }


def test_an_identity_failure_lists_the_alternatives_in_one_line() -> None:
    batch = StrictSchemaValidator().validate_batch([("organization", _placeholder())])

    expected = (
        "organization at <root>: matches none of the alternatives "
        "(constraint=anyOf, expected=At least schema:identifier required; "
        "At least githubOrganizationHandle required; "
        "At least infoscienceOrganizationIdentifier required)"
    )
    assert batch.warnings == [expected]


def test_an_excluded_entity_is_named() -> None:
    person = {
        "id": "https://github.com/alice",
        "type": "schema:Person",
        "shacl": "pulse:PersonShape",
        "identifiers": {
            "pulse:githubUsername": "https://github.com/alice",
            "uuid": str(uuid.uuid4()),
        },
        "idSource": "pulse:githubUsername",
        "schema:name": "Alice",
        "pulse:githubUsername": "https://github.com/alice",
    }
    reconciled = reconcile_entities(
        {
            "persons": [person],
            "organizations": [_placeholder()],
            "repositories": [],
            "articles": [],
            "memberships": [],
            "contributions": [],
        },
    )
    batch = StrictSchemaValidator().validate_batch(
        [("person", p) for p in reconciled.entities["persons"]]
        + [("organization", o) for o in reconciled.entities["organizations"]],
    )

    assembled = assemble_output(reconciled, batch, root_entity_type="person")

    excluded = [w for w in assembled.warnings if w.startswith("Excluded organization")]
    assert len(excluded) == 1
    assert "' ('AMAZON JP') due to strict validation errors" in excluded[0]
    assert "is not valid under any of the given schemas" not in excluded[0]
