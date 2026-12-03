from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import Field

from git_metadata_extractor.models import InternalModel
from git_metadata_extractor.validation.json_schema import schema_validator
from git_metadata_extractor.validation.metadata import strip_internal_metadata

if TYPE_CHECKING:
    from jsonschema import Draft7Validator

ENTITY_SCHEMA_NAME_MAP = {
    "person": "person",
    "persons": "person",
    "organization": "organization",
    "organizations": "organization",
    "repository": "repository",
    "repositories": "repository",
    "membership": "membership",
    "memberships": "membership",
    "contribution": "contribution",
    "contributions": "contribution",
    "article": "article",
    "articles": "article",
}


class ValidationResult(InternalModel):
    entity_type: str
    is_valid: bool
    errors: list[dict[str, str]] = Field(default_factory=list)


class BatchValidationResult(InternalModel):
    valid_entities: list[tuple[str, dict[str, Any]]] = Field(default_factory=list)
    invalid_entities: list[tuple[str, dict[str, Any], ValidationResult]] = Field(
        default_factory=list,
    )
    warnings: list[str] = Field(default_factory=list)


def _schema_name_for_entity(entity_type: str) -> str:
    schema_name = ENTITY_SCHEMA_NAME_MAP.get(entity_type.strip().lower())
    if schema_name is None:
        message = f"Unsupported strict schema entity type: {entity_type}"
        raise ValueError(message)
    return schema_name


def _json_error_path(path_tokens: list[Any]) -> str:
    if not path_tokens:
        return "<root>"
    return ".".join(str(token) for token in path_tokens)


@lru_cache(maxsize=8)
def _load_strict_schema(schema_name: str) -> dict[str, Any]:
    schema_path = (
        Path(__file__).resolve().parents[1]
        / "schema"
        / "json"
        / "strict"
        / f"{schema_name}.schema.json"
    )
    with schema_path.open(encoding="utf-8") as handle:
        parsed = json.load(handle)
    if not isinstance(parsed, dict):
        raise TypeError
    return parsed


class StrictSchemaValidator:
    """Strict JSON Schema validator for reconciled v2 entities."""

    def __init__(self) -> None:
        self._validator_cache: dict[str, Draft7Validator] = {}

    def _validator_for_entity(self, entity_type: str) -> Draft7Validator:
        schema_name = _schema_name_for_entity(entity_type)
        validator = self._validator_cache.get(schema_name)
        if validator is None:
            validator = schema_validator(_load_strict_schema(schema_name))
            self._validator_cache[schema_name] = validator
        return validator

    @staticmethod
    def _error_payload(error: Any) -> dict[str, str]:
        message = error.message
        expected = str(error.validator_value)
        # An anyOf/oneOf message quotes the whole entity and its expected value
        # is every branch's schema; the branches' descriptions say it in a line.
        branches = error.validator_value
        if error.validator in {"anyOf", "oneOf"} and isinstance(branches, list):
            described = [
                branch["description"]
                for branch in branches
                if isinstance(branch, dict)
                and isinstance(branch.get("description"), str)
            ]
            if described:
                message = "matches none of the alternatives"
                expected = "; ".join(described)
        return {
            "path": _json_error_path(list(error.path)),
            "message": message,
            "constraint": str(error.validator),
            "expected": expected,
        }

    def validate(self, entity_type: str, data: dict[str, Any]) -> ValidationResult:
        validator = self._validator_for_entity(entity_type)
        clean_data = {
            k: v for k, v in strip_internal_metadata(data).items() if v is not None
        }
        errors = sorted(
            validator.iter_errors(clean_data),
            key=lambda err: ([str(token) for token in err.path], err.message),
        )
        formatted_errors = [self._error_payload(error) for error in errors]
        return ValidationResult(
            entity_type=_schema_name_for_entity(entity_type),
            is_valid=not formatted_errors,
            errors=formatted_errors,
        )

    def validate_batch(
        self,
        entities: list[tuple[str, dict[str, Any]]],
    ) -> BatchValidationResult:
        result = BatchValidationResult()

        for entity_type, payload in entities:
            validation = self.validate(entity_type, payload)
            if validation.is_valid:
                result.valid_entities.append((validation.entity_type, payload))
                continue

            result.invalid_entities.append((validation.entity_type, payload, validation))
            for error in validation.errors:
                result.warnings.append(
                    (
                        f"{validation.entity_type} at {error['path']}: "
                        f"{error['message']} (constraint={error['constraint']}, "
                        f"expected={error['expected']})"
                    ),
                )

        return result
