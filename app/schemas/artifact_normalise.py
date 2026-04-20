"""Phase T — canonical artifact-shape normaliser.

Every writer (orchestrator SSE emission + persistence) routes the
responder's raw ``artifact_payload`` through this helper so downstream
consumers (pydantic ``Artifact`` response schema, frontend
``AgentArtifactSchema``, Mermaid renderer, history hydrator) can rely
on the canonical shape documented in ``docs/api.md §6.6``:

  - ``flowchart`` / ``diagram`` / ``text`` → ``content`` is a ``str``
  - ``calculator`` / ``configurator`` / ``card`` → ``content`` is a ``dict``
  - ``clarification`` → no artifact (``None``)

The responder can't return strings directly from the LLM tool-use
channel (tool schema forces ``artifact_payload`` to be an object),
so Claude wraps string-shape artifacts as ``{"content": "..."}``,
``{"mermaid": "..."}``, or ``{"source": "..."}``.  The normaliser
unwraps any of those forms into the canonical string.

When the responder returns something that can't be unwrapped (e.g.
``content`` is an int, or a flowchart payload is missing all of the
fallback keys), the normaliser returns the empty canonical value
(``""`` or ``{}``) and emits a structured ``[prox:error] ``
``code=artifact_shape_mismatch`` log line so dashboards can count
prompt drift.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from app.schemas.agent import OutputType

logger = logging.getLogger(__name__)

_STRING_VARIANTS = frozenset({
    OutputType.FLOWCHART.value,
    OutputType.DIAGRAM.value,              # deprecated (W-7) but still valid on-wire
    OutputType.DIAGRAM_STRUCTURAL.value,   # W-7 — Mermaid graph source
    OutputType.DIAGRAM_SPATIAL.value,      # W-7 — inline SVG source
    OutputType.TEXT.value,
})
_DICT_VARIANTS = frozenset({
    OutputType.CALCULATOR.value,
    OutputType.CONFIGURATOR.value,
    OutputType.CARD.value,
    OutputType.TABLE.value,
})


# ── Phase V — canonical artifact-shape inference ──────────────────────────
# Single source of truth shared by the verifier (shape enforcement) and
# the normaliser (variant dispatch).  One function here prevents the
# backend / verifier / frontend from drifting on how they categorise
# artifact shapes.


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

# Order matters — first match wins.  ``content`` is preferred because
# the Phase-T-tightened directive explicitly instructs Claude to use
# that key; ``mermaid`` and ``source`` are defence-in-depth for prompt
# drift and legacy rows.
_STRING_FALLBACK_KEYS = ("content", "mermaid", "source")


def normalise_artifact(
    output_type: OutputType | str | None,
    payload: Any,
) -> str | dict | None:
    """Normalise the responder's ``artifact_payload`` to canonical shape.

    Returns
    -------
    str
        For flowchart / diagram / text.  Empty string when ``payload``
        is unusable; a mismatch log line fires in that case.
    dict
        For calculator / configurator / card.  Empty dict when ``payload``
        is not a dict; a mismatch log line fires.
    None
        For clarification turns (no artifact is shipped).
    """
    ot = output_type.value if hasattr(output_type, "value") else (output_type or "")

    if ot == OutputType.CLARIFICATION.value:
        return None

    if ot in _STRING_VARIANTS:
        return _normalise_string(ot, payload)
    if ot in _DICT_VARIANTS:
        return _normalise_dict(ot, payload)

    # Unknown variant — log once and return the payload as-is so an
    # older frontend that knows how to read it isn't penalised.  A
    # stricter alternative would be to raise, but that hurts forward
    # compatibility more than it helps.
    _log_mismatch(ot or "<unknown>", expected="str|dict", got=type(payload).__name__)
    return payload


def _normalise_string(output_type: str, payload: Any) -> str:
    """flowchart / diagram / text → canonical ``str`` content."""
    if isinstance(payload, str):
        return payload
    if payload is None:
        return ""
    if isinstance(payload, dict):
        for key in _STRING_FALLBACK_KEYS:
            v = payload.get(key)
            if isinstance(v, str) and v:
                return v
        # No recognisable wrapping key.  Fall through to mismatch.
    _log_mismatch(output_type, expected="str", got=_describe(payload))
    return ""


def _normalise_dict(output_type: str, payload: Any) -> dict:
    """calculator / configurator / card / table → canonical ``dict`` content."""
    if isinstance(payload, dict):
        # Phase U — table variant has a stricter shape contract:
        # ``columns`` (list[str]), ``rows`` (list[list[str]]) with
        # row-width invariant.  Enforce here so every downstream
        # consumer (pydantic, frontend zod, React renderer) gets a
        # guaranteed-clean dict.
        if output_type == OutputType.TABLE.value:
            return _normalise_table_payload(payload)
        return payload
    if payload is None:
        return {}
    # Some upstream code might have accidentally JSON-stringified the
    # dict before passing it in — try a best-effort decode so the
    # artifact renders instead of silently going blank.
    if isinstance(payload, str):
        stripped = payload.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    if output_type == OutputType.TABLE.value:
                        return _normalise_table_payload(parsed)
                    return parsed
            except json.JSONDecodeError:
                pass
    _log_mismatch(output_type, expected="dict", got=_describe(payload))
    return {}


def _normalise_table_payload(raw: dict) -> dict:
    """Enforce the Phase-U table contract: canonical keys
    ``{title, columns: list[str], rows: list[list[str]]}`` with
    ``len(row) == len(columns)`` for every row.

    Misaligned rows are dropped (each one logs
    ``[prox:error] code=artifact_shape_mismatch reason=table_row_width``).
    Cells are coerced: ``None`` → ``""``, numbers → ``str(n)``.
    When ``columns`` is absent or malformed, returns ``{}`` + logs one
    ``reason=table_missing_columns`` line so the frontend's empty-state
    renderer kicks in instead of an exception.
    """
    title = raw.get("title") if isinstance(raw.get("title"), str) else ""

    cols_raw = raw.get("columns")
    if not isinstance(cols_raw, list) or not all(isinstance(c, (str, int, float)) for c in cols_raw):
        _log_mismatch(
            OutputType.TABLE.value,
            expected="dict(columns:list[str], rows:list[list[str]])",
            got=f"dict(keys={list(raw.keys())[:5]}) reason=table_missing_columns",
        )
        return {}
    columns = [str(c) for c in cols_raw]

    rows_raw = raw.get("rows")
    if rows_raw is None:
        # Empty table is valid — the UI renders an empty-state hint.
        return {"title": title, "columns": columns, "rows": []}
    if not isinstance(rows_raw, list):
        _log_mismatch(
            OutputType.TABLE.value,
            expected="rows:list[list[str]]",
            got=f"{_describe(rows_raw)} reason=table_rows_not_list",
        )
        return {"title": title, "columns": columns, "rows": []}

    expected_width = len(columns)
    rows: list[list[str]] = []
    for row in rows_raw:
        if not isinstance(row, list):
            _log_mismatch(
                OutputType.TABLE.value,
                expected=f"list[str] (len={expected_width})",
                got=f"{_describe(row)} reason=table_row_width",
            )
            continue
        if len(row) != expected_width:
            _log_mismatch(
                OutputType.TABLE.value,
                expected=f"row with {expected_width} cells",
                got=f"row with {len(row)} cells reason=table_row_width",
            )
            continue
        coerced: list[str] = []
        for cell in row:
            if cell is None:
                coerced.append("")
            elif isinstance(cell, str):
                coerced.append(cell)
            else:
                coerced.append(str(cell))
        rows.append(coerced)
    return {"title": title, "columns": columns, "rows": rows}


def _describe(x: Any) -> str:
    if x is None:
        return "None"
    if isinstance(x, dict):
        keys = list(x.keys())[:5]
        return f"dict(keys={keys})"
    return type(x).__name__


def _log_mismatch(output_type: str, *, expected: str, got: str) -> None:
    body = json.dumps({
        "code":        "artifact_shape_mismatch",
        "output_type": output_type,
        "expected":    expected,
        "got":         got,
        "source":      "artifact_normalise",
    })
    # Two-channel write: the stdlib logger (captured by test harnesses
    # via ``caplog``) + a raw stdout line tagged with ``[prox:error] ``
    # so the observability dashboards can parse without parsing log
    # records.  Matches the Phase P / Phase Q / Phase R conventions.
    logger.warning("artifact_shape_mismatch output_type=%s expected=%s got=%s",
                   output_type, expected, got)
    print(f"[prox:error] {body}")
