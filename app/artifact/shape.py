"""Output-type → content-shape inference.

Single source of truth for which ``OutputType`` values carry string
content vs typed-dict content. Used by the normaliser and by any code
that needs to validate shape before rendering.
"""
from __future__ import annotations

from typing import Any

from app.schemas.response import OutputType


_STRING_VARIANTS = frozenset({
    OutputType.FLOWCHART.value,
    OutputType.DIAGRAM_STRUCTURAL.value,   # Mermaid graph / classDiagram / erDiagram
    OutputType.DIAGRAM_SPATIAL.value,      # inline SVG source
    OutputType.TEXT.value,
})
_DICT_VARIANTS = frozenset({
    OutputType.CALCULATOR.value,
    OutputType.CONFIGURATOR.value,
    OutputType.CARD.value,
    OutputType.TABLE.value,
    # Stepper carries a typed dict: {title, steps: [{n, text, page, section}]}.
    # The normaliser's dict path falls through as pass-through; per-shape
    # validation lives in the frontend's Zod schema for the renderer
    # since the shape is simple enough to enforce there.
    OutputType.STEPPER.value,
})


def shape_for_output_type(output_type: OutputType | str | None) -> str:
    """Return ``"str"`` for string-shape variants,
    ``"dict"`` for typed-payload variants, ``"none"`` for
    clarification / unknown (no enforcement).

    Accepts either an ``OutputType`` enum value or the raw string
    literal so callers don't have to import the enum.
    """
    ot = output_type.value if hasattr(output_type, "value") else (output_type or "")
    if ot in _STRING_VARIANTS:
        return "str"
    if ot in _DICT_VARIANTS:
        return "dict"
    return "none"


def payload_matches_output_type(
    output_type: OutputType | str | None,
    payload: Any,
) -> bool:
    """True when ``payload`` already has the canonical shape for
    ``output_type`` (per ``docs/api.md §6.6``).

    - string variants → payload must be a non-empty ``str``.
    - dict variants → payload must be a ``dict``.  Per-variant key
      validation lives in the normaliser's specific branches; this
      helper is the coarse type gate the Verifier uses.
    - clarification / unknown → any payload acceptable (no enforcement).
    """
    shape = shape_for_output_type(output_type)
    if shape == "str":
        return isinstance(payload, str) and len(payload) > 0
    if shape == "dict":
        return isinstance(payload, dict)
    return True
