"""An optional one-sentence rationale on the per-entity refiners' answers.

The refiners return patches of whitelisted fields. A model may add why it
proposed them; that sentence is evidence for the provenance trace, recorded as
`gme:reason` on the statements the patch produces, and never merged into the
entity. It is optional, so an answer without it validates as before, and it is
cut rather than rejected when too long: a retry would cost more output than
the sentence saves.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BeforeValidator, Field

#: Key under which a refiner returns the rationale beside its patch.
RATIONALE_KEY = "_rationale"
RATIONALE_MAX_CHARS = 240

RATIONALE_INSTRUCTION = (
    "When you propose a change, you may add `rationale`: one short sentence "
    "(at most 20 words) saying why."
)


def _short_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text[:RATIONALE_MAX_CHARS] or None


Rationale = Annotated[str | None, BeforeValidator(_short_text)]


def rationale_field() -> Any:
    return Field(
        default=None,
        description=(
            "Optional. One short sentence (at most 20 words) on why the change "
            "is proposed. Omit when proposing no change."
        ),
    )


def with_rationale(patch: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """`patch`, plus the model's rationale when the patch changes something."""
    rationale = _short_text(payload.get("rationale"))
    if patch and rationale:
        return {**patch, RATIONALE_KEY: rationale}
    return patch


__all__ = [
    "RATIONALE_INSTRUCTION",
    "RATIONALE_KEY",
    "Rationale",
    "rationale_field",
    "with_rationale",
]
