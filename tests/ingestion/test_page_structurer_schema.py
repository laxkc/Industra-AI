"""
Unit tests for services.ingestion.page_structurer_schema — pure data transforms,
no Anthropic / no I/O.
"""

from __future__ import annotations

import pytest

from app.services.ingestion import page_structurer_schema as ps


# ── Enums ────────────────────────────────────────────────────────────────────

def test_page_types_covers_expected_set():
    expected = {"cover", "toc", "safety", "specs", "procedural",
                "tips", "maintenance", "parts", "warranty", "other"}
    assert expected == set(ps.PAGE_TYPES)


def test_severities_lowercase_only():
    assert ps.SEVERITIES == frozenset({"note", "caution", "warning", "danger"})


def test_table_types_include_troubleshooting():
    assert "troubleshooting" in ps.TABLE_TYPES


# ── parse_table_rows ─────────────────────────────────────────────────────────

def test_parse_table_rows_skips_empty_problem():
    data = {"table_rows": [
        {"problem": "A", "causes": ["c"], "solutions": ["s"]},
        {"problem": "", "causes": []},
        {"problem": "  ", "causes": []},
    ]}
    rows = ps.parse_table_rows(data, 10)
    assert len(rows) == 1
    assert rows[0].problem == "A"


def test_parse_table_rows_skips_non_dict_entries():
    data = {"table_rows": ["not a dict", 42, None, {"problem": "ok"}]}
    rows = ps.parse_table_rows(data, 10)
    assert len(rows) == 1


def test_parse_table_rows_strips_whitespace_from_causes_and_solutions():
    data = {"table_rows": [{
        "problem": "P",
        "causes": ["  cause a  ", "", "   ", "cause b"],
        "solutions": ["fix 1", "  fix 2  "],
    }]}
    rows = ps.parse_table_rows(data, 10)
    assert rows[0].causes == ["cause a", "cause b"]
    assert rows[0].solutions == ["fix 1", "fix 2"]


def test_parse_table_rows_uses_default_table_id_when_missing():
    data = {"table_rows": [{"problem": "P"}]}
    rows = ps.parse_table_rows(data, 17)
    assert rows[0].table_id == "tbl_17_tr"


def test_parse_table_rows_empty_input():
    assert ps.parse_table_rows({}, 1) == []
    assert ps.parse_table_rows({"table_rows": []}, 1) == []


# ── parse_tables ─────────────────────────────────────────────────────────────

def test_parse_tables_normalises_unknown_type_to_other():
    data = {"tables": [{"table_type": "weird", "headers": [], "rows": []}]}
    tables = ps.parse_tables(data, 5)
    assert tables[0].table_type == "other"


def test_parse_tables_defaults_missing_type_to_specs():
    data = {"tables": [{"headers": [], "rows": []}]}
    tables = ps.parse_tables(data, 5)
    assert tables[0].table_type == "specs"


def test_parse_tables_drops_empty_rows():
    data = {"tables": [{
        "table_type": "specs",
        "headers": ["a"],
        "rows": [
            {"a": "1"},
            {},            # empty dict → dropped
            {"a": "  "},   # all-whitespace value → dropped (row becomes empty)
            {"a": ""},     # empty value → dropped
            "not a dict",  # → dropped
        ],
    }]}
    tables = ps.parse_tables(data, 5)
    assert len(tables[0].rows) == 1
    assert tables[0].rows[0] == {"a": "1"}


def test_parse_tables_stringifies_values():
    data = {"tables": [{
        "table_type": "specs",
        "headers": ["amp"],
        "rows": [{"amp": 150}],  # integer value
    }]}
    tables = ps.parse_tables(data, 5)
    assert tables[0].rows[0] == {"amp": "150"}


def test_parse_tables_uses_default_table_id_pattern():
    data = {"tables": [
        {"table_type": "specs", "headers": [], "rows": [{"a": "x"}]},
        {"table_type": "specs", "headers": [], "rows": [{"a": "x"}]},
    ]}
    tables = ps.parse_tables(data, 22)
    assert tables[0].table_id == "tbl_22_1"
    assert tables[1].table_id == "tbl_22_2"


# ── parse_warnings ───────────────────────────────────────────────────────────

def test_parse_warnings_accepts_string_form():
    data = {"warnings": ["WARNING: something bad"]}
    warns = ps.parse_warnings(data)
    assert len(warns) == 1
    assert warns[0].text == "WARNING: something bad"
    assert warns[0].severity == "warning"


def test_parse_warnings_accepts_dict_form():
    data = {"warnings": [{"text": "DANGER: hot", "severity": "danger"}]}
    warns = ps.parse_warnings(data)
    assert warns[0].severity == "danger"


def test_parse_warnings_unknown_severity_falls_back_to_warning():
    data = {"warnings": [{"text": "X", "severity": "chill"}]}
    warns = ps.parse_warnings(data)
    assert warns[0].severity == "warning"


def test_parse_warnings_skips_empty_text():
    data = {"warnings": [
        {"text": "", "severity": "danger"},
        {"text": "   ", "severity": "danger"},
        {"text": "valid", "severity": "note"},
    ]}
    warns = ps.parse_warnings(data)
    assert len(warns) == 1
    assert warns[0].severity == "note"


def test_parse_warnings_skips_invalid_types():
    data = {"warnings": [42, None, True, {"text": "ok"}]}
    warns = ps.parse_warnings(data)
    assert len(warns) == 1


# ── validate_and_fill / failed_page ──────────────────────────────────────────

def test_validate_and_fill_fills_all_fields_with_defaults():
    sp = ps.validate_and_fill({}, 1, model="m")
    assert sp.page_number == 1
    assert sp.section_title is None
    assert sp.steps == []
    assert sp.figures == []
    assert sp.table_rows == []
    assert sp.tables == []
    assert sp.warnings == []
    assert sp.page_type == "other"
    assert sp.parse_failed is False


def test_validate_and_fill_invalid_page_type_falls_back_to_other():
    sp = ps.validate_and_fill({"page_type": "bogus"}, 1, model="m")
    assert sp.page_type == "other"


def test_validate_and_fill_preserves_section_and_page_number():
    sp = ps.validate_and_fill({"page_number": 99, "section_title": "Install"}, 99, model="m")
    assert sp.page_number == 99
    assert sp.section_title == "Install"


def test_failed_page_has_empty_lists_and_parse_failed_true():
    fp = ps.failed_page(7, model="m")
    assert fp.parse_failed is True
    assert fp.page_number == 7
    assert fp.tables == []
    assert fp.table_rows == []
    assert fp.warnings == []


def test_to_dict_round_trip_preserves_shape():
    sp = ps.validate_and_fill({
        "page_number": 10,
        "section_title": "X",
        "tables": [{"table_type": "specs", "headers": ["a"], "rows": [{"a": "1"}]}],
        "table_rows": [{"problem": "P"}],
        "warnings": [{"text": "W", "severity": "warning"}],
    }, 10, model="m")
    d = sp.to_dict()
    for key in ("tables", "table_rows", "warnings"):
        assert key in d
    assert d["tables"][0]["table_type"] == "specs"
    assert d["table_rows"][0]["problem"] == "P"
    assert d["warnings"][0]["severity"] == "warning"
