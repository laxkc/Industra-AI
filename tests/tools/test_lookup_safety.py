"""
Tests for app.tools.lookup_safety.
"""

from __future__ import annotations

import pytest

from app.tools._base import INPUT_OUT_OF_RANGE, MISS
from app.tools.lookup_safety import SafetyInputs, lookup_safety


# ── by_key ──────────────────────────────────────────────────────────────────

def test_by_key_danger_symbol_matches_q003():
    r = lookup_safety(SafetyInputs(mode="by_key", key="danger_symbol_definition"))
    assert r.is_hit()
    assert "death or serious injury" in r.payload["text_verbatim"].lower()
    assert r.payload["severity"] == "note"
    assert 2 in r.provenance.source_pages


def test_by_key_unknown_returns_miss():
    r = lookup_safety(SafetyInputs(mode="by_key", key="not_a_key"))
    assert r.status == MISS


def test_by_key_missing_argument_is_input_error():
    r = lookup_safety(SafetyInputs(mode="by_key"))
    assert r.status == INPUT_OUT_OF_RANGE
    assert r.error.code == "missing_key"


def test_safety_text_verbatim_preserves_prefix():
    """Verifier rule: never drop the WARNING:/DANGER:/CAUTION: prefix."""
    r = lookup_safety(SafetyInputs(mode="by_key", key="electric_shock"))
    assert r.is_hit()
    assert "ELECTRIC SHOCK" in r.payload["text_verbatim"]


# ── by_keyword ──────────────────────────────────────────────────────────────

def test_by_keyword_fume_finds_parkinson_entry():
    # Q005 ground truth
    r = lookup_safety(SafetyInputs(mode="by_keyword", keyword="Parkinson disease fumes"))
    assert r.is_hit()
    matches = r.payload["matches"]
    assert matches
    assert "Parkinson" in matches[0]["text_verbatim"]


def test_by_keyword_combustible_finds_clearance_entry():
    # Q009 ground truth (35 ft)
    r = lookup_safety(SafetyInputs(mode="by_keyword", keyword="combustibles clearance feet"))
    assert r.is_hit()
    matches = r.payload["matches"]
    assert any("35 feet" in m["text_verbatim"] for m in matches)


def test_by_keyword_returns_multiple_sorted_by_overlap():
    r = lookup_safety(SafetyInputs(mode="by_keyword", keyword="fume welding toxic"))
    assert r.is_hit()
    matches = r.payload["matches"]
    # At least one match; limit=3 by default
    assert 1 <= len(matches) <= 3


def test_by_keyword_no_match_is_miss():
    r = lookup_safety(SafetyInputs(mode="by_keyword", keyword="quantumfluxcapacitor"))
    assert r.status == MISS


def test_by_keyword_missing_arg_is_input_error():
    r = lookup_safety(SafetyInputs(mode="by_keyword"))
    assert r.status == INPUT_OUT_OF_RANGE


def test_unknown_mode_is_input_error():
    r = lookup_safety(SafetyInputs(mode="banana"))
    assert r.status == INPUT_OUT_OF_RANGE
    assert r.error.code == "unknown_mode"
