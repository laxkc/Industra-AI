"""
Tests for app.tools.lookup_troubleshooting.
"""

from __future__ import annotations

import pytest

from app.tools._base import INPUT_OUT_OF_RANGE, MISS
from app.tools.lookup_troubleshooting import TroubleshootingInputs, lookup_troubleshooting


# ── by_key ──────────────────────────────────────────────────────────────────

def test_by_key_porosity_matches_q077():
    r = lookup_troubleshooting(TroubleshootingInputs(mode="by_key", key="porosity"))
    assert r.is_hit()
    assert r.payload["key"] == "porosity"
    causes = [row["cause"] for row in r.payload["rows"]]
    assert any("polarity" in c.lower() for c in causes)
    assert 37 in r.provenance.source_pages


def test_by_key_with_process_filter_allows_match():
    r = lookup_troubleshooting(TroubleshootingInputs(
        mode="by_key", key="porosity", process_filter="MIG"))
    assert r.is_hit()


def test_by_key_with_wrong_process_filter_returns_miss():
    r = lookup_troubleshooting(TroubleshootingInputs(
        mode="by_key", key="porosity", process_filter="Stick"))
    assert r.status == MISS
    assert r.error.code == "process_mismatch"


def test_by_key_unknown_returns_miss_with_suggestions():
    r = lookup_troubleshooting(TroubleshootingInputs(mode="by_key", key="vanished"))
    assert r.status == MISS
    assert r.error.suggestions, "expected suggestions for unknown key"


def test_by_key_missing_arg_is_input_error():
    r = lookup_troubleshooting(TroubleshootingInputs(mode="by_key"))
    assert r.status == INPUT_OUT_OF_RANGE


# ── by_symptom ──────────────────────────────────────────────────────────────

def test_by_symptom_bird_nest_matches_q089():
    r = lookup_troubleshooting(TroubleshootingInputs(
        mode="by_symptom", symptom="wire bird nest during welding"))
    assert r.is_hit()
    matches = r.payload["matches"]
    assert matches[0]["key"] == "birds_nest"


def test_by_symptom_spatter_matches_q078():
    r = lookup_troubleshooting(TroubleshootingInputs(
        mode="by_symptom", symptom="excessive spatter"))
    assert r.is_hit()
    matches = r.payload["matches"]
    assert matches[0]["key"] == "excessive_spatter"


def test_by_symptom_no_match_is_miss():
    r = lookup_troubleshooting(TroubleshootingInputs(
        mode="by_symptom", symptom="zzzzz banana quantum"))
    assert r.status == MISS


def test_by_symptom_respects_process_filter():
    # Weak arc strength is TIG/Stick only; filter by Stick should still match.
    r = lookup_troubleshooting(TroubleshootingInputs(
        mode="by_symptom", symptom="weak arc strength welding",
        process_filter="Stick"))
    assert r.is_hit()
    assert any(m["key"] == "weak_arc_strength" for m in r.payload["matches"])


def test_by_symptom_missing_arg_is_input_error():
    r = lookup_troubleshooting(TroubleshootingInputs(mode="by_symptom"))
    assert r.status == INPUT_OUT_OF_RANGE


def test_symptom_match_preserves_verbatim_rows():
    """Rows must quote the manual's cause/solution text verbatim."""
    r = lookup_troubleshooting(TroubleshootingInputs(mode="by_key", key="porosity"))
    assert r.is_hit()
    # The first cause in the manual is "Incorrect polarity" (with that exact capitalisation-ish)
    first = r.payload["rows"][0]
    assert first["cause"] == "Incorrect polarity"


def test_unknown_process_filter_is_input_error():
    r = lookup_troubleshooting(TroubleshootingInputs(
        mode="by_key", key="porosity", process_filter="Laser"))
    assert r.status == INPUT_OUT_OF_RANGE
    assert r.error.code == "unknown_process_filter"


def test_limit_parameter_caps_matches():
    r = lookup_troubleshooting(TroubleshootingInputs(
        mode="by_symptom", symptom="wire not feeding", limit=1))
    assert r.is_hit()
    assert len(r.payload["matches"]) == 1
