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

from app.schemas.agent import OutputType
from app.schemas.artifact_normalise import normalise_artifact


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


def test_flowchart_empty_when_no_string_key(caplog):
    caplog.set_level(logging.WARNING, logger="app.schemas.artifact_normalise")
    out = normalise_artifact(OutputType.FLOWCHART, {"foo": 1, "bar": [1, 2]})
    assert out == ""
    # Mismatch logged so dashboards can count drift.
    assert any("artifact_shape_mismatch" in r.message for r in caplog.records)


def test_flowchart_none_returns_empty_string():
    assert normalise_artifact(OutputType.FLOWCHART, None) == ""


def test_diagram_behaves_identically_to_flowchart():
    assert normalise_artifact(OutputType.DIAGRAM, "graph LR; A-->B") == "graph LR; A-->B"
    assert normalise_artifact(OutputType.DIAGRAM, {"content": "graph LR;"}) == "graph LR;"


# ── Phase W-7: the two new diagram subtypes normalise like strings ─────────

def test_diagram_structural_string_passthrough():
    """DIAGRAM_STRUCTURAL is Mermaid source — canonical shape is a
    non-empty string; the normaliser unwraps the tool-use ``content``
    wrapping the same way flowchart does."""
    assert normalise_artifact(OutputType.DIAGRAM_STRUCTURAL, "graph LR; F-->G") == "graph LR; F-->G"
    assert normalise_artifact(
        OutputType.DIAGRAM_STRUCTURAL, {"content": "graph LR;"}
    ) == "graph LR;"


def test_diagram_spatial_string_passthrough():
    """DIAGRAM_SPATIAL is inline SVG source — same canonical string
    shape; the frontend renderer handles sanitisation (W-14)."""
    svg = "<svg viewBox='0 0 400 300'><line x1='0' y1='0' x2='100' y2='100'/></svg>"
    assert normalise_artifact(OutputType.DIAGRAM_SPATIAL, svg) == svg
    assert normalise_artifact(
        OutputType.DIAGRAM_SPATIAL, {"content": svg}
    ) == svg


def test_diagram_subtypes_shape_for_output_type_returns_str():
    """Both new subtypes live in the ``"str"`` shape bucket so the
    verifier's shape check accepts string payloads for them."""
    from app.schemas.artifact_normalise import shape_for_output_type
    assert shape_for_output_type(OutputType.DIAGRAM_STRUCTURAL) == "str"
    assert shape_for_output_type(OutputType.DIAGRAM_SPATIAL) == "str"


def test_diagram_subtypes_payload_matches_accepts_strings():
    from app.schemas.artifact_normalise import payload_matches_output_type
    assert payload_matches_output_type(OutputType.DIAGRAM_STRUCTURAL, "graph LR;") is True
    assert payload_matches_output_type(OutputType.DIAGRAM_SPATIAL, "<svg/>") is True
    # Dicts fail — they'd wrap the content, not *be* it.
    assert payload_matches_output_type(OutputType.DIAGRAM_STRUCTURAL, {"content": "x"}) is False
    assert payload_matches_output_type(OutputType.DIAGRAM_SPATIAL, {"content": "x"}) is False


def test_text_string_passthrough():
    assert normalise_artifact(OutputType.TEXT, "## Hello") == "## Hello"


# ── Dict-shape variants (calculator / configurator / card) ──────────────────

def test_calculator_dict_passthrough():
    payload = {"duty_cycle_percent": 25, "current_amps": 200}
    assert normalise_artifact(OutputType.CALCULATOR, payload) is payload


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


def test_calculator_json_stringified_dict_decodes_best_effort():
    """Legacy rows / pre-Phase-4 callers sometimes JSON-stringified the
    dict.  Don't silently drop a recoverable payload."""
    out = normalise_artifact(
        OutputType.CALCULATOR,
        '{"duty_cycle_percent": 25}',
    )
    assert out == {"duty_cycle_percent": 25}


def test_calculator_none_returns_empty_dict():
    assert normalise_artifact(OutputType.CALCULATOR, None) == {}


# ── Clarification: no artifact at all ──────────────────────────────────────

def test_clarification_returns_none():
    assert normalise_artifact(OutputType.CLARIFICATION, {"anything": True}) is None
    assert normalise_artifact(OutputType.CLARIFICATION, None) is None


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


def test_no_log_on_happy_path(capsys):
    normalise_artifact(OutputType.FLOWCHART, "flowchart TD; A-->B")
    normalise_artifact(OutputType.CALCULATOR, {"x": 1})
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
