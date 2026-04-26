"""Top-level normaliser dispatch + the string / table / SVG-coalesce paths.

Calculator-specific normalisation lives in ``calculator.py``.
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as _ET
from typing import Any

from app.schemas.response import OutputType

from .log import _describe, _log_mismatch
from .shape import _DICT_VARIANTS, _STRING_VARIANTS


# Order matters — first match wins.  ``content`` is the documented key
# the skill prompts request; the rest are defence-in-depth for the
# wrapper shapes Claude Haiku emits when it ignores the instruction.
_STRING_FALLBACK_KEYS = ("content", "mermaid", "source", "svg", "xml")

# Helpers for multi-root SVG detection and coalescing.
_SVG_OPEN_RE = re.compile(r"<svg\b", re.I)
_SVG_BLOCK_RE = re.compile(r"<svg(\b[^>]*)>(.*?)</svg>", re.S | re.I)
_VIEWBOX_ATTR_RE = re.compile(r'viewBox\s*=\s*["\']([^"\']+)["\']', re.I)


def _coalesce_svg_roots(source: str, output_type: str) -> str:
    """If ``source`` contains multiple concatenated root ``<svg>`` elements,
    stack them vertically inside a single container SVG and return it.
    Returns ``source`` unchanged when there is exactly one root element.
    """
    # Fast exit: zero or one <svg opener means nothing to coalesce.
    if len(_SVG_OPEN_RE.findall(source)) <= 1:
        return source

    # Try to parse as XML. A single-root SVG (possibly with nested <svg>
    # children) succeeds; multiple root elements raise ParseError.
    try:
        _ET.fromstring(source)
        return source  # valid single-root SVG
    except _ET.ParseError:
        pass

    # Multiple concatenated SVG roots — extract each block.
    blocks = _SVG_BLOCK_RE.findall(source)  # [(attrs_str, body_str), ...]
    if len(blocks) <= 1:
        return source

    _log_mismatch(
        output_type,
        expected="single <svg> root",
        got=f"{len(blocks)} <svg> roots reason=multiple_svg_roots",
    )

    gap = 16.0
    max_w = 0.0
    parsed: list[tuple[float, float, float, float, str]] = []

    for attrs, body in blocks:
        vb_m = _VIEWBOX_ATTR_RE.search(attrs)
        if not vb_m:
            continue
        parts = vb_m.group(1).split()
        try:
            x0, y0, w, h = float(parts[0]), float(parts[1]), float(parts[2]), float(parts[3])
        except (ValueError, IndexError):
            continue
        if w <= 0 or h <= 0:
            continue
        parsed.append((x0, y0, w, h, body))
        if w > max_w:
            max_w = w

    if not parsed:
        # Cannot compute layout — return original; sanitiser will report the error.
        return source

    y_offset = 0.0
    inner: list[str] = []
    for x0, y0, w, h, body in parsed:
        x_shift = (max_w - w) / 2
        inner.append(
            f'<svg viewBox="{x0:g} {y0:g} {w:g} {h:g}"'
            f' x="{x_shift:g}" y="{y_offset:g}"'
            f' width="{w:g}" height="{h:g}">'
            f"{body}</svg>"
        )
        y_offset += h + gap

    total_h = y_offset - gap
    return (
        f'<svg viewBox="0 0 {max_w:g} {total_h:g}"'
        f' xmlns="http://www.w3.org/2000/svg">'
        + "".join(inner)
        + "</svg>"
    )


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
        When ``output_type`` is None.
    """
    ot = output_type.value if hasattr(output_type, "value") else (output_type or "")

    if not ot:
        return None

    if ot in _STRING_VARIANTS:
        result = _normalise_string(ot, payload)
        if ot == OutputType.DIAGRAM_SPATIAL.value:
            result = _coalesce_svg_roots(result, ot)
        return result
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
    # Late import to avoid a circular dep — calculator.py imports from
    # this module for the helpers it reuses.
    from .calculator import _normalise_calculator_payload

    if isinstance(payload, dict):
        if output_type == OutputType.TABLE.value:
            return _normalise_table_payload(payload)
        if output_type == OutputType.CALCULATOR.value:
            return _normalise_calculator_payload(payload)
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
                    if output_type == OutputType.CALCULATOR.value:
                        return _normalise_calculator_payload(parsed)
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
