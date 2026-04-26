"""Calculator-specific normalisation.

Shape contract (see ``docs/api.md §9.2`` "Calculator interactive shape"):

  {
    "title":       str,
    "description": str,
    "inputs":      [ {id, label, type: "number"|"select", ...} ],
    "output":      {id, label, unit, format?, reference_page?},
    "table":       [ {<input_id>: ..., <output_id>: num} ],
    "lookup":      {strategy: "exact"|"interpolate_linear"|"nearest_documented"},
    "fallback":    {tool?: "compute_from_table", formula_cite?: {page, section}},
    "grounding":   {table_source_pages: [int], row_citations: [{row_index, page, quote}]}
  }

Rules enforced here:

  - inputs[].id unique; each id is a non-empty string
  - every table row has a value for every input_id + the output_id
  - select inputs: table values must be in options[].value
  - number inputs: table values must be in [min, max] when declared
  - output values must be numeric
  - >= 2 valid rows required (single-row calculators ship zero interactivity)
  - grounding.row_citations[] must cover every surviving row (no row → no
    citation = drop row)
  - lookup.strategy defaults to "interpolate_linear" when absent

Invalid rows are dropped (not fatal); when fewer than 2 survive, returns
``{}`` so the responder's strict-artifact-contract guard fires.
"""
from __future__ import annotations

from typing import Any

from app.schemas.response import OutputType

from .log import _describe, _log_mismatch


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
