"""
Unit tests for services.ingestion.chunker — pure Python, no I/O.

Covers:
  - Existing chunk types: text, steps, figure, legacy table
  - New chunk types: table_troubleshooting, table_spec, warning
  - Back-compat: pages without structured.tables[] still get a legacy 'table' chunk
  - Filters: short text / empty figures skipped, troubleshooting skipped from tables[]
"""

from __future__ import annotations

import pytest

from app.services.ingestion import chunker
from app.services.ingestion.chunker import (
    CHUNK_FIGURE,
    CHUNK_STEPS,
    CHUNK_TABLE,
    CHUNK_TABLE_SPEC,
    CHUNK_TABLE_TROUBLESHOOTING,
    CHUNK_TEXT,
    CHUNK_WARNING,
    ALL_CHUNK_TYPES,
    chunks_for_page,
)


# ── Fixtures ─────────────────────────────────────────────────────────────────

def _page(**overrides) -> dict:
    """Build a minimal page_data dict with structured key."""
    base = {
        "page_number": 7,
        "raw_text": "",
        "image_paths": [],
        "screenshot_path": "/assets/documents/x/images/page_007_screenshot.png",
        "structured": {
            "section_title": "Setup",
            "page_type": "procedural",
            "steps": [],
            "figures": [],
            "has_table": False,
            "table_description": None,
            "table_rows": [],
            "tables": [],
            "warnings": [],
        },
    }
    struct_overrides = overrides.pop("structured", {})
    base.update(overrides)
    base["structured"].update(struct_overrides)
    return base


# ── Constants / enum ─────────────────────────────────────────────────────────

def test_all_chunk_types_enum_matches_constants():
    assert CHUNK_TEXT in ALL_CHUNK_TYPES
    assert CHUNK_STEPS in ALL_CHUNK_TYPES
    assert CHUNK_FIGURE in ALL_CHUNK_TYPES
    assert CHUNK_TABLE in ALL_CHUNK_TYPES
    assert CHUNK_TABLE_TROUBLESHOOTING in ALL_CHUNK_TYPES
    assert CHUNK_TABLE_SPEC in ALL_CHUNK_TYPES
    assert CHUNK_WARNING in ALL_CHUNK_TYPES
    assert len(ALL_CHUNK_TYPES) == 7


# ── Text ────────────────────────────────────────────────────────────────────

def test_text_below_min_is_skipped():
    page = _page(raw_text="Short.")
    out = chunks_for_page(page)
    assert not any(c.chunk_type == CHUNK_TEXT for c in out)


def test_text_above_min_produces_one_chunk():
    page = _page(raw_text="A" * 200)
    out = chunks_for_page(page)
    text_chunks = [c for c in out if c.chunk_type == CHUNK_TEXT]
    assert len(text_chunks) == 1
    assert text_chunks[0].page_number == 7
    assert text_chunks[0].section_heading == "Setup"


def test_text_over_max_splits_with_overlap():
    text = ("word " * 800).strip()  # ~4000 chars, > MAX_CHARS=3200
    page = _page(raw_text=text)
    out = chunks_for_page(page)
    text_chunks = [c for c in out if c.chunk_type == CHUNK_TEXT]
    assert len(text_chunks) >= 2


# ── Steps ───────────────────────────────────────────────────────────────────

def test_steps_joined_into_single_chunk():
    steps = ["1. Open panel", "2. Connect ground clamp", "3. Set polarity"]
    page = _page(structured={"steps": steps})
    out = chunks_for_page(page)
    step_chunks = [c for c in out if c.chunk_type == CHUNK_STEPS]
    assert len(step_chunks) == 1
    assert "Open panel" in step_chunks[0].text
    assert step_chunks[0].metadata["step_count"] == 3


def test_empty_steps_produces_no_chunk():
    page = _page(structured={"steps": []})
    assert not any(c.chunk_type == CHUNK_STEPS for c in chunks_for_page(page))


# ── Figures ─────────────────────────────────────────────────────────────────

def test_figure_chunk_includes_description_and_labels():
    figure = {
        "figure_id": "fig_7_1",
        "description": "Polarity switch detail showing DCEP position",
        "labels": ["DCEP", "DCEN", "OFF"],
    }
    page = _page(structured={"figures": [figure]})
    out = chunks_for_page(page)
    fig_chunks = [c for c in out if c.chunk_type == CHUNK_FIGURE]
    assert len(fig_chunks) == 1
    assert "Polarity switch" in fig_chunks[0].text
    assert "DCEP" in fig_chunks[0].text
    assert fig_chunks[0].metadata["figure_id"] == "fig_7_1"


def test_figure_without_description_skipped():
    figure = {"figure_id": "f1", "description": "", "labels": ["x"]}
    page = _page(structured={"figures": [figure]})
    assert not any(c.chunk_type == CHUNK_FIGURE for c in chunks_for_page(page))


# ── Troubleshooting rows (new chunk type) ────────────────────────────────────

def test_troubleshooting_row_produces_row_level_chunk():
    row = {
        "table_id": "tbl_17_1",
        "problem": "Wire will not feed",
        "causes": ["Drive roll slipping", "Worn liner"],
        "solutions": ["Increase drive roll tension", "Replace liner"],
    }
    page = _page(structured={"table_rows": [row]})
    out = chunks_for_page(page)
    rows = [c for c in out if c.chunk_type == CHUNK_TABLE_TROUBLESHOOTING]
    assert len(rows) == 1
    text = rows[0].text
    assert "Problem: Wire will not feed" in text
    assert "Drive roll slipping" in text
    assert "Replace liner" in text
    assert rows[0].metadata["table_id"] == "tbl_17_1"
    assert rows[0].metadata["row_index"] == 0


def test_troubleshooting_short_row_skipped():
    row = {"problem": "x", "causes": [], "solutions": []}
    page = _page(structured={"table_rows": [row]})
    assert not any(c.chunk_type == CHUNK_TABLE_TROUBLESHOOTING for c in chunks_for_page(page))


def test_multiple_troubleshooting_rows_each_become_a_chunk():
    rows = [
        {
            "problem": f"Problem number {i} with extra text so the chunk is long enough",
            "causes": ["cause a", "cause b"],
            "solutions": ["solution a"],
        }
        for i in range(3)
    ]
    page = _page(structured={"table_rows": rows})
    out = chunks_for_page(page)
    tr_chunks = [c for c in out if c.chunk_type == CHUNK_TABLE_TROUBLESHOOTING]
    assert len(tr_chunks) == 3


# ── Specs / settings tables (new chunk type) ─────────────────────────────────

def test_specs_table_produces_one_chunk_with_headers_and_rows():
    table = {
        "table_id": "tbl_23_1",
        "table_type": "specs",
        "caption": "MIG settings for mild steel",
        "headers": ["Thickness", "Voltage", "Wire Speed"],
        "rows": [
            {"Thickness": "3/16", "Voltage": "18.5 V", "Wire Speed": "320 ipm"},
            {"Thickness": "1/4",  "Voltage": "19.0 V", "Wire Speed": "350 ipm"},
        ],
        "notes": "For 0.035 wire with 75/25 gas",
    }
    page = _page(structured={"tables": [table]})
    out = chunks_for_page(page)
    specs = [c for c in out if c.chunk_type == CHUNK_TABLE_SPEC]
    assert len(specs) == 1
    text = specs[0].text
    assert "MIG settings" in text
    assert "Thickness" in text and "Voltage" in text
    assert "18.5 V" in text
    assert "75/25 gas" in text
    assert specs[0].metadata["row_count"] == 2
    assert specs[0].metadata["header_count"] == 3


def test_troubleshooting_table_in_tables_list_is_skipped():
    # table_type='troubleshooting' in tables[] should be ignored because
    # those rows are emitted separately via table_rows.
    table = {
        "table_id": "dup",
        "table_type": "troubleshooting",
        "caption": "Troubleshooting matrix",
        "headers": ["Problem", "Cause", "Fix"],
        "rows": [{"Problem": "x", "Cause": "y", "Fix": "z"}],
    }
    page = _page(structured={"tables": [table]})
    assert not any(c.chunk_type == CHUNK_TABLE_SPEC for c in chunks_for_page(page))


# ── Warnings (new chunk type) ────────────────────────────────────────────────

def test_warning_string_form_produces_verbatim_chunk():
    warning = (
        "WARNING: Electric shock hazard. Disconnect input power before servicing "
        "any internal components."
    )
    page = _page(structured={"warnings": [warning]})
    out = chunks_for_page(page)
    w = [c for c in out if c.chunk_type == CHUNK_WARNING]
    assert len(w) == 1
    assert w[0].text == warning  # verbatim, not paraphrased
    assert w[0].metadata["severity"] == "warning"


def test_warning_dict_form_preserves_severity():
    warning = {
        "text": "DANGER: Hot surfaces may cause serious burns. Allow machine to cool before handling.",
        "severity": "danger",
    }
    page = _page(structured={"warnings": [warning]})
    out = chunks_for_page(page)
    w = [c for c in out if c.chunk_type == CHUNK_WARNING]
    assert len(w) == 1
    assert w[0].metadata["severity"] == "danger"


def test_short_warning_skipped():
    page = _page(structured={"warnings": ["TOO SHORT"]})
    assert not any(c.chunk_type == CHUNK_WARNING for c in chunks_for_page(page))


# ── Back-compat: legacy table chunk ──────────────────────────────────────────

def test_legacy_table_emitted_when_no_structured_tables():
    # Old-style page: has_table + table_description set, no tables[] key
    page = _page(structured={
        "has_table": True,
        "table_description": "Duty cycle table for MIG at 200A output",
    })
    out = chunks_for_page(page)
    tables = [c for c in out if c.chunk_type == CHUNK_TABLE]
    assert len(tables) == 1
    assert "Duty cycle" in tables[0].text
    assert tables[0].metadata.get("legacy_fallback") is True


def test_legacy_table_suppressed_when_new_tables_present():
    # New-style page: structured.tables[] populated → legacy table chunk NOT emitted.
    # Use a realistic-size spec table so it clears the MIN_CHARS threshold.
    page = _page(structured={
        "has_table": True,
        "table_description": "should be suppressed",
        "tables": [{
            "table_type": "specs",
            "caption": "MIG settings for mild steel at common thicknesses",
            "headers": ["Thickness", "Voltage", "Wire Speed"],
            "rows": [
                {"Thickness": "3/16 in", "Voltage": "18.5 V", "Wire Speed": "320 ipm"},
                {"Thickness": "1/4 in",  "Voltage": "19.0 V", "Wire Speed": "350 ipm"},
            ],
        }],
    })
    out = chunks_for_page(page)
    assert not any(c.chunk_type == CHUNK_TABLE for c in out)
    assert any(c.chunk_type == CHUNK_TABLE_SPEC for c in out)


# ── Full-page integration ────────────────────────────────────────────────────

def test_full_page_integration_produces_all_types_in_order():
    page = _page(
        raw_text="A" * 200,
        structured={
            "steps": ["1. Do thing", "2. Do other thing"],
            "figures": [{
                "figure_id": "fig_7_1",
                "description": "Something important",
                "labels": ["X"],
            }],
            "table_rows": [{
                "problem": "Problem text long enough to pass min chars requirement",
                "causes": ["cause"],
                "solutions": ["fix"],
            }],
            "tables": [{
                "table_type": "specs",
                "caption": "Settings",
                "headers": ["A", "B"],
                "rows": [{"A": "1", "B": "2"}, {"A": "3", "B": "4"}],
            }],
            "warnings": ["WARNING: ensure all safety precautions are followed before servicing."],
        },
    )
    out = chunks_for_page(page)
    types_in_order = [c.chunk_type for c in out]
    # 1 text, 1 steps, 1 figure, 1 table_troubleshooting, 1 table_spec, 1 warning
    assert types_in_order == [
        CHUNK_TEXT,
        CHUNK_STEPS,
        CHUNK_FIGURE,
        CHUNK_TABLE_TROUBLESHOOTING,
        CHUNK_TABLE_SPEC,
        CHUNK_WARNING,
    ]


# ── Format helpers ───────────────────────────────────────────────────────────

def test_format_troubleshooting_row_handles_partial_rows():
    row = {"problem": "P", "causes": [], "solutions": ["fix"]}
    text = chunker._format_troubleshooting_row(row)
    assert "Problem: P" in text
    assert "Solutions: fix" in text
    assert "Possible causes" not in text  # empty causes omitted


def test_format_spec_table_handles_empty_rows():
    table = {"caption": "Empty", "headers": ["A"], "rows": []}
    text = chunker._format_spec_table(table)
    assert "Table: Empty" in text
    assert "Columns: A" in text
