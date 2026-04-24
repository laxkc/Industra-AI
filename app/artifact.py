"""Canonical artifact-shape normaliser.

The responder and persistence path route every ``artifact_payload``
through this module so downstream consumers (Pydantic schema, frontend
renderer, history hydrator) see the canonical shape from
``docs/api.md §6.6``:

  - ``flowchart`` / ``diagram`` / ``text`` → ``content`` is a ``str``
  - ``calculator`` / ``configurator`` / ``card`` / ``table`` → ``content`` is a ``dict``

Claude's tool-use channel forces ``artifact_payload`` to be an object,
so string-shape variants arrive wrapped as ``{"content": "..."}``,
``{"mermaid": "..."}``, or ``{"source": "..."}``. The normaliser
unwraps any of these into the canonical string.

When the payload can't be unwrapped (e.g. ``content`` is an int), the
normaliser returns an empty canonical value (``""`` or ``{}``) and
logs ``[prox:error] code=artifact_shape_mismatch`` so dashboards can
count prompt drift.
"""

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as _ET
from typing import Any

from app.schemas.response import OutputType

logger = logging.getLogger(__name__)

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
})


# ── Artifact-shape inference ─────────────────────────────────────────────
# Single source of truth for which output types carry string content vs
# dict content. Used by the normaliser and by any code that needs to
# validate shape before rendering.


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


# ── Calculator payload normaliser ───────────────────────────────────────────
# Shape contract (see docs/api.md §9.2 "Calculator interactive shape"):
#
#   {
#     "title":       str,
#     "description": str,
#     "inputs":      [ {id, label, type: "number"|"select", ...} ],
#     "output":      {id, label, unit, format?, reference_page?},
#     "table":       [ {<input_id>: ..., <output_id>: num} ],
#     "lookup":      {strategy: "exact"|"interpolate_linear"|"nearest_documented"},
#     "fallback":    {tool?: "compute_from_table", formula_cite?: {page, section}},
#     "grounding":   {table_source_pages: [int], row_citations: [{row_index, page, quote}]}
#   }
#
# Rules enforced here:
#   - inputs[].id unique; each id is a non-empty string
#   - every table row has a value for every input_id + the output_id
#   - select inputs: table values must be in options[].value
#   - number inputs: table values must be in [min, max] when declared
#   - output values must be numeric
#   - ≥ 2 valid rows required (single-row calculators ship zero interactivity)
#   - grounding.row_citations[] must cover every surviving row (no row → no citation = drop row)
#   - lookup.strategy defaults to "interpolate_linear" when absent
#
# Invalid rows are dropped (not fatal); when < 2 survive, returns {}
# so the responder's strict-artifact-contract guard fires.

_VALID_LOOKUP_STRATEGIES = frozenset({
    "exact", "interpolate_linear", "nearest_documented",
})


def _normalise_calculator_payload(raw: dict) -> dict:
    title = raw.get("title") if isinstance(raw.get("title"), str) else ""
    description = raw.get("description") if isinstance(raw.get("description"), str) else ""

    inputs = _normalise_calculator_inputs(raw.get("inputs"))
    if not inputs:
        _log_mismatch(
            OutputType.CALCULATOR.value,
            expected="inputs:list[InputSpec]",
            got=f"{_describe(raw.get('inputs'))} reason=calculator_inputs_empty",
        )
        return {}

    output = _normalise_calculator_output(raw.get("output"))
    if output is None:
        _log_mismatch(
            OutputType.CALCULATOR.value,
            expected="output:{id,label,unit}",
            got=f"{_describe(raw.get('output'))} reason=calculator_output_invalid",
        )
        return {}

    # Row coercion uses the spec of each input to enforce type/range/option constraints.
    input_ids = [i["id"] for i in inputs]
    raw_rows = raw.get("table")
    if not isinstance(raw_rows, list):
        _log_mismatch(
            OutputType.CALCULATOR.value,
            expected="table:list[dict]",
            got=f"{_describe(raw_rows)} reason=calculator_table_not_list",
        )
        return {}

    # Build the grounding citation map up-front so we can attach / drop in lockstep
    # with the row-validation loop.  Missing citations drop the row rather than the
    # whole calculator — partial grounding is still useful as long as ≥ 2 rows survive.
    grounding = raw.get("grounding") or {}
    row_citations_raw = grounding.get("row_citations") if isinstance(grounding, dict) else None
    citations_by_index: dict[int, dict] = {}
    if isinstance(row_citations_raw, list):
        for c in row_citations_raw:
            if not isinstance(c, dict):
                continue
            idx = c.get("row_index")
            if not isinstance(idx, int):
                continue
            page = c.get("page")
            quote = c.get("quote")
            if not isinstance(page, int) or not isinstance(quote, str) or not quote.strip():
                continue
            citations_by_index[idx] = {"row_index": idx, "page": page, "quote": quote}

    cleaned_rows: list[dict] = []
    kept_citations: list[dict] = []
    for raw_index, row in enumerate(raw_rows):
        if not isinstance(row, dict):
            _log_mismatch(
                OutputType.CALCULATOR.value,
                expected="table row:dict",
                got=f"{_describe(row)} reason=calculator_row_not_dict",
            )
            continue
        coerced = _coerce_calculator_row(row, inputs, output)
        if coerced is None:
            continue
        cite = citations_by_index.get(raw_index)
        if cite is None:
            _log_mismatch(
                OutputType.CALCULATOR.value,
                expected=f"row_citation for row_index={raw_index}",
                got="missing reason=calculator_row_citation_missing",
            )
            continue
        # Rewrite the citation's row_index to match the cleaned row's position.
        kept_citations.append({
            "row_index": len(cleaned_rows),
            "page": cite["page"],
            "quote": cite["quote"],
        })
        cleaned_rows.append(coerced)

    if len(cleaned_rows) < 2:
        _log_mismatch(
            OutputType.CALCULATOR.value,
            expected="table with ≥ 2 rows",
            got=f"{len(cleaned_rows)} row(s) reason=calculator_table_too_small",
        )
        return {}

    lookup = raw.get("lookup") if isinstance(raw.get("lookup"), dict) else {}
    strategy = lookup.get("strategy")
    if strategy not in _VALID_LOOKUP_STRATEGIES:
        strategy = "interpolate_linear"
    fallback_message = lookup.get("fallback_message") if isinstance(lookup.get("fallback_message"), str) else None

    # fallback block — optional; only kept when shape is sane.
    fallback_clean: dict[str, Any] = {}
    fb = raw.get("fallback")
    if isinstance(fb, dict):
        tool = fb.get("tool")
        if tool == "compute_from_table":
            fallback_clean["tool"] = tool
        cite = fb.get("formula_cite")
        if isinstance(cite, dict):
            page = cite.get("page")
            section = cite.get("section")
            if isinstance(page, int) and isinstance(section, str) and section.strip():
                fallback_clean["formula_cite"] = {"page": page, "section": section}

    source_pages_raw = grounding.get("table_source_pages") if isinstance(grounding, dict) else None
    if isinstance(source_pages_raw, list):
        source_pages = sorted({p for p in source_pages_raw if isinstance(p, int)})
    else:
        # Derive from the surviving citations so the renderer still has a page list.
        source_pages = sorted({c["page"] for c in kept_citations})

    out: dict[str, Any] = {
        "title":       title,
        "description": description,
        "inputs":      inputs,
        "output":      output,
        "table":       cleaned_rows,
        "lookup":      {"strategy": strategy},
        "grounding":   {
            "table_source_pages": source_pages,
            "row_citations":      kept_citations,
        },
    }
    if fallback_message is not None:
        out["lookup"]["fallback_message"] = fallback_message
    if fallback_clean:
        out["fallback"] = fallback_clean
    return out


def _normalise_calculator_inputs(raw: Any) -> list[dict]:
    """Validate the ``inputs`` list, return only the well-shaped entries."""
    if not isinstance(raw, list) or not raw:
        return []
    seen_ids: set[str] = set()
    out: list[dict] = []
    for spec in raw:
        if not isinstance(spec, dict):
            continue
        id_ = spec.get("id")
        if not isinstance(id_, str) or not id_.strip() or id_ in seen_ids:
            continue
        label = spec.get("label") if isinstance(spec.get("label"), str) else id_
        itype = spec.get("type")
        if itype == "number":
            mn = spec.get("min")
            mx = spec.get("max")
            default = spec.get("default")
            cleaned: dict[str, Any] = {
                "id": id_, "label": label, "type": "number",
            }
            if isinstance(mn, (int, float)): cleaned["min"] = mn
            if isinstance(mx, (int, float)): cleaned["max"] = mx
            if isinstance(default, (int, float)): cleaned["default"] = default
            if isinstance(spec.get("step"), (int, float)): cleaned["step"] = spec["step"]
            if isinstance(spec.get("unit"), str): cleaned["unit"] = spec["unit"]
            seen_ids.add(id_)
            out.append(cleaned)
        elif itype == "select":
            opts_raw = spec.get("options")
            if not isinstance(opts_raw, list) or not opts_raw:
                continue
            opts: list[dict] = []
            for o in opts_raw:
                if not isinstance(o, dict):
                    continue
                v = o.get("value")
                l = o.get("label") if isinstance(o.get("label"), str) else None
                if isinstance(v, (str, int, float)):
                    opts.append({"value": str(v), "label": l or str(v)})
            if not opts:
                continue
            default = spec.get("default")
            cleaned = {
                "id": id_, "label": label, "type": "select", "options": opts,
            }
            if isinstance(default, (str, int, float)) and str(default) in {o["value"] for o in opts}:
                cleaned["default"] = str(default)
            else:
                cleaned["default"] = opts[0]["value"]
            seen_ids.add(id_)
            out.append(cleaned)
    return out


def _normalise_calculator_output(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    id_ = raw.get("id")
    label = raw.get("label")
    unit = raw.get("unit")
    if not isinstance(id_, str) or not id_.strip():
        return None
    if not isinstance(label, str) or not label.strip():
        return None
    if not isinstance(unit, str) or not unit.strip():
        return None
    out = {"id": id_, "label": label, "unit": unit}
    fmt = raw.get("format")
    if isinstance(fmt, str) and fmt in {"integer", "percent"} or (
        isinstance(fmt, str) and fmt.startswith("decimal:")
    ):
        out["format"] = fmt
    if isinstance(raw.get("reference_page"), int):
        out["reference_page"] = raw["reference_page"]
    return out


def _coerce_calculator_row(row: dict, inputs: list[dict], output: dict) -> dict | None:
    """Return the coerced row dict or None if any value is out of spec."""
    out: dict[str, Any] = {}
    for spec in inputs:
        key = spec["id"]
        if key not in row:
            return None
        v = row[key]
        if spec["type"] == "number":
            if not isinstance(v, (int, float)):
                return None
            mn = spec.get("min")
            mx = spec.get("max")
            if mn is not None and v < mn:
                return None
            if mx is not None and v > mx:
                return None
            out[key] = v
        else:  # select
            s = str(v)
            if s not in {o["value"] for o in spec["options"]}:
                return None
            out[key] = s
    out_key = output["id"]
    if out_key not in row:
        return None
    out_val = row[out_key]
    if not isinstance(out_val, (int, float)):
        return None
    out[out_key] = out_val
    return out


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
    # Emit a stdout line so observability dashboards can count shape
    # mismatches without parsing log records.
    logger.warning("artifact_shape_mismatch output_type=%s expected=%s got=%s",
                   output_type, expected, got)
    print(f"[prox:error] {body}")
