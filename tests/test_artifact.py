"""Phase T regression — one helper normalises every
``artifact_payload`` the responder hands back into the canonical wire
shape documented in ``docs/api.md §6.6``.

Without this helper the orchestrator persisted whatever Claude
returned, the pydantic ``Artifact.content: str`` schema 500'd on
reload for dict-shaped payloads, and the frontend Mermaid renderer
received a dict where it expected a string.
"""

from __future__ import annotations

import json
import logging

import pytest

from app.schemas.response import OutputType
from app.artifact import normalise_artifact


# ── String-shape variants (flowchart / diagram / text) ──────────────────────

def test_flowchart_string_passthrough():
    out = normalise_artifact(OutputType.FLOWCHART, "flowchart TD; A-->B")
    assert out == "flowchart TD; A-->B"


def test_flowchart_dict_with_content_key_unwraps_to_string():
    out = normalise_artifact(
        OutputType.FLOWCHART,
        {"content": "flowchart TD; A-->B"},
    )
    assert out == "flowchart TD; A-->B"


def test_flowchart_dict_with_mermaid_key_unwraps_to_string():
    """Defence-in-depth: the directive no longer offers ``mermaid`` as
    a key, but old / drifting LLMs might still emit it.  The normaliser
    unwraps and logs the mismatch."""
    out = normalise_artifact(
        OutputType.FLOWCHART,
        {"mermaid": "flowchart TD; A-->B"},
    )
    assert out == "flowchart TD; A-->B"


def test_flowchart_dict_with_source_key_unwraps_to_string():
    out = normalise_artifact(
        OutputType.FLOWCHART,
        {"source": "flowchart TD; A-->B"},
    )
    assert out == "flowchart TD; A-->B"


# ── R-6 — expanded wrapper keys ─────────────────────────────────────────────
# Claude Haiku sometimes emits ``{"svg": "<svg>…</svg>"}`` or
# ``{"xml": "<svg>…</svg>"}`` for the diagram_spatial variant instead
# of the instructed ``content`` key.  Before R-6 these shapes fell to
# the empty-string mismatch path, producing a blank artifact in the UI.

def test_diagram_spatial_dict_with_svg_key_unwraps_to_string():
    svg_src = "<svg viewBox='0 0 100 100'><line x1='0' y1='0' x2='10' y2='10'/></svg>"
    out = normalise_artifact(OutputType.DIAGRAM_SPATIAL, {"svg": svg_src})
    assert out == svg_src


def test_diagram_spatial_dict_with_xml_key_unwraps_to_string():
    svg_src = "<svg viewBox='0 0 100 100'><rect width='10' height='10'/></svg>"
    out = normalise_artifact(OutputType.DIAGRAM_SPATIAL, {"xml": svg_src})
    assert out == svg_src


def test_flowchart_dict_with_svg_key_unwraps_too():
    """svg/xml are generic fallback keys; they work for Mermaid
    artifacts too.  Not the typical path but covered to keep the
    behaviour consistent across string variants."""
    out = normalise_artifact(
        OutputType.FLOWCHART,
        {"svg": "flowchart TD; A-->B"},
    )
    assert out == "flowchart TD; A-->B"


def test_content_still_wins_over_new_keys_when_both_present():
    """Drift guard: if a payload carries BOTH ``content`` and ``svg``,
    the instructed key (``content``) must win so adding ``svg`` to
    the fallback list doesn't accidentally demote the primary path."""
    out = normalise_artifact(
        OutputType.DIAGRAM_SPATIAL,
        {"content": "primary", "svg": "secondary"},
    )
    assert out == "primary"


def test_fallback_keys_roster_matches_plan():
    """Pin the exact order so a quiet removal / reordering fires
    a visible regression.  Order matters — ``content`` must stay
    first."""
    from app.artifact import _STRING_FALLBACK_KEYS
    assert _STRING_FALLBACK_KEYS == ("content", "mermaid", "source", "svg", "xml")


def test_flowchart_empty_when_no_string_key(caplog):
    caplog.set_level(logging.WARNING, logger="app.schemas.artifact_normalise")
    out = normalise_artifact(OutputType.FLOWCHART, {"foo": 1, "bar": [1, 2]})
    assert out == ""
    # Mismatch logged so dashboards can count drift.
    assert any("artifact_shape_mismatch" in r.message for r in caplog.records)


def test_flowchart_none_returns_empty_string():
    assert normalise_artifact(OutputType.FLOWCHART, None) == ""


def test_diagram_structural_string_passthrough():
    """DIAGRAM_STRUCTURAL is Mermaid source. The normaliser unwraps the
    tool-use ``content`` wrapping the same way flowchart does."""
    assert normalise_artifact(OutputType.DIAGRAM_STRUCTURAL, "graph LR; F-->G") == "graph LR; F-->G"
    assert normalise_artifact(
        OutputType.DIAGRAM_STRUCTURAL, {"content": "graph LR;"}
    ) == "graph LR;"


def test_diagram_spatial_string_passthrough():
    """DIAGRAM_SPATIAL is inline SVG source — same canonical string shape."""
    svg = "<svg viewBox='0 0 400 300'><line x1='0' y1='0' x2='100' y2='100'/></svg>"
    assert normalise_artifact(OutputType.DIAGRAM_SPATIAL, svg) == svg
    assert normalise_artifact(
        OutputType.DIAGRAM_SPATIAL, {"content": svg}
    ) == svg


def test_diagram_subtypes_shape_for_output_type_returns_str():
    """Both new subtypes live in the ``"str"`` shape bucket so the
    verifier's shape check accepts string payloads for them."""
    from app.artifact import shape_for_output_type
    assert shape_for_output_type(OutputType.DIAGRAM_STRUCTURAL) == "str"
    assert shape_for_output_type(OutputType.DIAGRAM_SPATIAL) == "str"


def test_diagram_subtypes_payload_matches_accepts_strings():
    from app.artifact import payload_matches_output_type
    assert payload_matches_output_type(OutputType.DIAGRAM_STRUCTURAL, "graph LR;") is True
    assert payload_matches_output_type(OutputType.DIAGRAM_SPATIAL, "<svg/>") is True
    # Dicts fail — they'd wrap the content, not *be* it.
    assert payload_matches_output_type(OutputType.DIAGRAM_STRUCTURAL, {"content": "x"}) is False
    assert payload_matches_output_type(OutputType.DIAGRAM_SPATIAL, {"content": "x"}) is False


def test_text_string_passthrough():
    assert normalise_artifact(OutputType.TEXT, "## Hello") == "## Hello"


# ── Dict-shape variants (calculator / configurator / card) ──────────────────

def test_configurator_dict_passthrough():
    payload = {"process": "MIG", "welding_current_amps": [120, 200]}
    assert normalise_artifact(OutputType.CONFIGURATOR, payload) is payload


def test_card_dict_passthrough():
    payload = {"title": "Specs", "rows": [{"label": "Max", "value": "200"}]}
    assert normalise_artifact(OutputType.CARD, payload) is payload


def test_calculator_non_dict_returns_empty_dict(caplog):
    caplog.set_level(logging.WARNING, logger="app.schemas.artifact_normalise")
    out = normalise_artifact(OutputType.CALCULATOR, 42)
    assert out == {}
    assert any("artifact_shape_mismatch" in r.message for r in caplog.records)


def test_calculator_none_returns_empty_dict():
    assert normalise_artifact(OutputType.CALCULATOR, None) == {}


# ── Calculator interactive shape ─────────────────────────────────────────────
# See docs/api.md §9.2.  Normaliser enforces:
#   - inputs[] + output + table[] shape
#   - row citations mandatory per row
#   - ≥ 2 rows survive validation
#   - select/number constraints on each row value
#   - reject rows that violate constraints (not the whole calculator)


def _valid_calculator(
    *,
    extra_inputs: list[dict] | None = None,
    extra_rows: list[dict] | None = None,
    extra_citations: list[dict] | None = None,
) -> dict:
    """Baseline interactive calculator with two inputs, three rows, and
    matching grounding citations.  Tests mutate copies to exercise
    each failure mode in isolation."""
    inputs = [
        {
            "id": "voltage", "label": "Voltage", "type": "select",
            "options": [
                {"value": "120", "label": "120 V"},
                {"value": "240", "label": "240 V"},
            ],
            "default": "240",
        },
        {
            "id": "amperage", "label": "Amperage", "type": "number",
            "min": 30, "max": 220, "default": 140, "unit": "A",
        },
    ]
    if extra_inputs: inputs.extend(extra_inputs)
    rows = [
        {"voltage": "240", "amperage": 140, "duty_cycle": 60},
        {"voltage": "240", "amperage": 200, "duty_cycle": 30},
        {"voltage": "240", "amperage": 220, "duty_cycle": 20},
    ]
    if extra_rows: rows.extend(extra_rows)
    citations = [
        {"row_index": 0, "page": 18, "quote": "60% at 140A / 240V"},
        {"row_index": 1, "page": 18, "quote": "30% at 200A / 240V"},
        {"row_index": 2, "page": 18, "quote": "20% at 220A / 240V"},
    ]
    if extra_citations: citations.extend(extra_citations)
    return {
        "title": "Duty Cycle Calculator",
        "description": "Compute duty cycle for a given amperage + voltage.",
        "inputs": inputs,
        "output": {
            "id": "duty_cycle", "label": "Duty cycle",
            "unit": "%", "format": "percent",
        },
        "table": rows,
        "lookup": {"strategy": "interpolate_linear"},
        "grounding": {
            "table_source_pages": [18],
            "row_citations": citations,
        },
    }


def test_calculator_well_formed_passes_through():
    out = normalise_artifact(OutputType.CALCULATOR, _valid_calculator())
    assert out["title"] == "Duty Cycle Calculator"
    assert len(out["inputs"]) == 2
    assert len(out["table"]) == 3
    assert out["lookup"]["strategy"] == "interpolate_linear"
    assert len(out["grounding"]["row_citations"]) == 3


def test_calculator_drops_row_with_missing_input_id(caplog):
    caplog.set_level(logging.WARNING, logger="app.schemas.artifact_normalise")
    payload = _valid_calculator()
    # Append a row that's missing the ``amperage`` key + its citation.
    payload["table"].append({"voltage": "240", "duty_cycle": 10})
    payload["grounding"]["row_citations"].append(
        {"row_index": 3, "page": 18, "quote": "orphan"},
    )
    out = normalise_artifact(OutputType.CALCULATOR, payload)
    assert len(out["table"]) == 3  # the malformed row was dropped


def test_calculator_drops_row_with_invalid_select_value():
    payload = _valid_calculator()
    # voltage="480" isn't in options — row must be dropped.
    payload["table"].append({"voltage": "480", "amperage": 140, "duty_cycle": 99})
    payload["grounding"]["row_citations"].append(
        {"row_index": 3, "page": 18, "quote": "bogus"},
    )
    out = normalise_artifact(OutputType.CALCULATOR, payload)
    assert len(out["table"]) == 3
    assert all(r["voltage"] == "240" for r in out["table"])


def test_calculator_drops_row_outside_number_range():
    payload = _valid_calculator()
    # amperage=500 violates max=220.
    payload["table"].append({"voltage": "240", "amperage": 500, "duty_cycle": 5})
    payload["grounding"]["row_citations"].append(
        {"row_index": 3, "page": 18, "quote": "out of range"},
    )
    out = normalise_artifact(OutputType.CALCULATOR, payload)
    assert all(r["amperage"] <= 220 for r in out["table"])


def test_calculator_drops_row_without_citation(caplog):
    """Missing citation = ungrounded row = dropped.  Tests the hard
    grounding guard the plan calls out."""
    caplog.set_level(logging.WARNING, logger="app.schemas.artifact_normalise")
    payload = _valid_calculator()
    # Append a structurally-valid row but no matching citation entry.
    payload["table"].append({"voltage": "120", "amperage": 90, "duty_cycle": 60})
    out = normalise_artifact(OutputType.CALCULATOR, payload)
    assert len(out["table"]) == 3  # uncited row dropped, originals kept
    assert any(
        "calculator_row_citation_missing" in r.message
        for r in caplog.records
    )


def test_calculator_rejects_when_fewer_than_two_rows(caplog):
    """Single-row tables are not interactive — reject whole calculator."""
    caplog.set_level(logging.WARNING, logger="app.schemas.artifact_normalise")
    payload = _valid_calculator()
    payload["table"] = payload["table"][:1]
    payload["grounding"]["row_citations"] = payload["grounding"]["row_citations"][:1]
    out = normalise_artifact(OutputType.CALCULATOR, payload)
    assert out == {}
    assert any(
        "calculator_table_too_small" in r.message
        for r in caplog.records
    )


def test_calculator_rejects_when_output_missing_unit():
    payload = _valid_calculator()
    del payload["output"]["unit"]
    out = normalise_artifact(OutputType.CALCULATOR, payload)
    assert out == {}


def test_calculator_defaults_lookup_strategy_to_interpolate():
    """Missing ``lookup.strategy`` defaults to ``interpolate_linear`` —
    nearest-below silently lies on sparse manuals (see refactor plan)."""
    payload = _valid_calculator()
    del payload["lookup"]
    out = normalise_artifact(OutputType.CALCULATOR, payload)
    assert out["lookup"]["strategy"] == "interpolate_linear"


def test_calculator_fallback_block_kept_when_sane():
    payload = _valid_calculator()
    payload["fallback"] = {
        "tool": "compute_from_table",
        "formula_cite": {"page": 19, "section": "Duty cycle formula"},
    }
    out = normalise_artifact(OutputType.CALCULATOR, payload)
    assert out["fallback"]["tool"] == "compute_from_table"
    assert out["fallback"]["formula_cite"]["page"] == 19


def test_none_output_type_returns_none():
    assert normalise_artifact(None, {"anything": True}) is None
    assert normalise_artifact("", None) is None


# ── Log-line contract (paired with [prox:error] stdout tag) ────────────────

def test_mismatch_emits_structured_prox_error_line(capsys):
    normalise_artifact(OutputType.FLOWCHART, {"unknown_key": "nope"})
    captured = capsys.readouterr()
    lines = [l for l in captured.out.splitlines() if l.startswith("[prox:error]")]
    assert len(lines) == 1, f"expected exactly one [prox:error] line, got {lines}"
    body = json.loads(lines[0][len("[prox:error] "):])
    assert body == {
        "code":        "artifact_shape_mismatch",
        "output_type": "flowchart",
        "expected":    "str",
        "got":         "dict(keys=['unknown_key'])",
        "source":      "artifact_normalise",
    }


# ── diagram_spatial multi-root coalescing ──────────────────────────────────

def test_diagram_spatial_multiple_svgs_coalesced(capsys):
    """Two concatenated <svg> roots are wrapped in a single container SVG."""
    svg1 = "<svg viewBox='0 0 400 200'><rect x='10' y='10' width='20' height='20'/></svg>"
    svg2 = "<svg viewBox='0 0 400 150'><circle cx='100' cy='75' r='30'/></svg>"
    out = normalise_artifact(OutputType.DIAGRAM_SPATIAL, svg1 + "\n" + svg2)
    assert isinstance(out, str)
    assert out.startswith("<svg viewBox=")
    assert "<rect" in out
    assert "<circle" in out
    # Mismatch logged for observability.
    captured = capsys.readouterr()
    assert any(
        "multiple_svg_roots" in l
        for l in captured.out.splitlines()
        if l.startswith("[prox:error]")
    )


def test_diagram_spatial_nested_svg_not_coalesced():
    """A single-root SVG that contains nested <svg> children is not wrapped."""
    svg = (
        "<svg viewBox='0 0 800 200'>"
        "<svg viewBox='0 0 400 200' x='0'><rect x='10' y='10' width='20' height='20'/></svg>"
        "<svg viewBox='0 0 400 200' x='400'><circle cx='200' cy='100' r='30'/></svg>"
        "</svg>"
    )
    out = normalise_artifact(OutputType.DIAGRAM_SPATIAL, svg)
    assert out == svg


def test_diagram_spatial_coalesce_only_for_spatial_not_flowchart(capsys):
    """_coalesce_svg_roots is only called for diagram_spatial, not for flowchart."""
    multi = "<svg viewBox='0 0 400 200'/>\n<svg viewBox='0 0 400 200'/>"
    # flowchart passes the string through without SVG-specific post-processing
    out = normalise_artifact(OutputType.FLOWCHART, multi)
    assert out == multi
    captured = capsys.readouterr()
    assert "multiple_svg_roots" not in captured.out


def test_no_log_on_happy_path(capsys):
    """Happy-path inputs don't emit ``[prox:error]`` lines.  Flowchart
    string + a well-formed interactive calculator both pass silently."""
    normalise_artifact(OutputType.FLOWCHART, "flowchart TD; A-->B")
    normalise_artifact(OutputType.CALCULATOR, _valid_calculator())
    captured = capsys.readouterr()
    assert "[prox:error]" not in captured.out


# ── Phase U — table variant ─────────────────────────────────────────────────

def test_table_dict_passthrough_with_aligned_rows():
    payload = {
        "title": "MIG vs TIG vs Stick",
        "columns": ["Process", "Max A", "Duty"],
        "rows": [
            ["MIG",   "220", "75–115 A"],
            ["TIG",   "175", "90–105 A"],
            ["Stick", "175", "60–100 A"],
        ],
    }
    out = normalise_artifact(OutputType.TABLE, payload)
    assert out["title"] == "MIG vs TIG vs Stick"
    assert out["columns"] == ["Process", "Max A", "Duty"]
    assert out["rows"] == [
        ["MIG", "220", "75–115 A"],
        ["TIG", "175", "90–105 A"],
        ["Stick", "175", "60–100 A"],
    ]


def test_table_coerces_non_string_cells(capsys):
    """Numbers become strings; None becomes ''.  No log — this is
    routine coercion, not shape drift."""
    out = normalise_artifact(OutputType.TABLE, {
        "title": "x",
        "columns": ["a", "b"],
        "rows": [
            [1, 2.5],
            [None, True],
        ],
    })
    assert out["rows"] == [["1", "2.5"], ["", "True"]]
    captured = capsys.readouterr()
    assert "[prox:error]" not in captured.out


def test_table_drops_misaligned_rows_and_logs(capsys):
    out = normalise_artifact(OutputType.TABLE, {
        "title": "x",
        "columns": ["a", "b"],
        "rows": [
            ["ok1", "ok2"],
            ["only_one"],                 # too short → drop
            ["three", "cells", "here"],   # too long → drop
            ["final", "row"],
        ],
    })
    assert out["rows"] == [["ok1", "ok2"], ["final", "row"]]
    captured = capsys.readouterr()
    error_lines = [
        l for l in captured.out.splitlines()
        if l.startswith("[prox:error]") and "table_row_width" in l
    ]
    assert len(error_lines) == 2


def test_table_missing_columns_returns_empty_dict(capsys):
    out = normalise_artifact(OutputType.TABLE, {"rows": [["x"]]})
    assert out == {}
    captured = capsys.readouterr()
    assert any(
        "table_missing_columns" in l
        for l in captured.out.splitlines()
        if l.startswith("[prox:error]")
    )


def test_table_empty_rows_renders_as_empty_table():
    """A table with columns but no rows is a legitimate shape — render
    an empty grid with a 'no results' hint instead of erroring."""
    out = normalise_artifact(OutputType.TABLE, {
        "title": "Empty",
        "columns": ["a", "b"],
    })
    assert out == {"title": "Empty", "columns": ["a", "b"], "rows": []}


def test_table_rejects_non_list_rows(capsys):
    out = normalise_artifact(OutputType.TABLE, {
        "title": "x",
        "columns": ["a"],
        "rows": "not a list",
    })
    assert out == {"title": "x", "columns": ["a"], "rows": []}
    captured = capsys.readouterr()
    assert any(
        "table_rows_not_list" in l
        for l in captured.out.splitlines()
        if l.startswith("[prox:error]")
    )


def test_table_decodes_json_stringified_payload():
    """Downstream writers that JSON-stringified the table dict before
    persistence must still round-trip cleanly."""
    out = normalise_artifact(
        OutputType.TABLE,
        '{"title": "x", "columns": ["a"], "rows": [["1"]]}',
    )
    assert out == {"title": "x", "columns": ["a"], "rows": [["1"]]}
