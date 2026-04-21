"""Phase Z-8 — targeted retry engine.

``build_redo_hint`` now dispatches on reason codes emitted by Z-7's
spec-grounding + semantic checks and produces a corrective prompt
specific to the failure.  When ``DIAGRAM_TARGETED_RETRY_ENABLED``
is off, the targeted branches are skipped and the existing generic
hint fires (pre-Z behaviour).

Covered reason codes:
  spec_grounded:<label>
  invalid_polarity:<got>_vs_<expected>
  edge_unbalanced:<to>→<from>
  step_order_inverted:<a>→<b>
  missing_technique_label:<kind>
"""

from __future__ import annotations

import pytest

from app.agents import verifier_agent as _va
from app.schemas.agent import Verification, VerdictAction


@pytest.fixture
def flag_on(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_TARGETED_RETRY_ENABLED", True)


@pytest.fixture
def flag_off(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_TARGETED_RETRY_ENABLED", False)


def _verdict(reason: str) -> Verification:
    return Verification(
        action=VerdictAction.REDO,
        grounded=True, safety_ok=True,
        ungrounded_spans=[], missing_safety_notes=[],
        reason=reason, source="rule", latency_ms=0,
        shape_ok=True, tool_ok=True,
    )


# ── Targeted hints fire when flag is on ────────────────────────────────────

def test_spec_grounded_hint_names_the_label(flag_on):
    hint = _va.build_redo_hint(_verdict("spec_grounded:Filler rod"))
    assert "Filler rod" in hint
    assert "spec" in hint.lower()
    assert "remove" in hint.lower() or "authoritative" in hint.lower()


def test_invalid_polarity_hint_names_both_sides(flag_on):
    hint = _va.build_redo_hint(_verdict("invalid_polarity:DCEN_vs_DCEP"))
    assert "DCEN" in hint
    assert "DCEP" in hint
    # Instruction is about swapping, not guessing.
    assert "polarity" in hint.lower()


def test_edge_unbalanced_hint_shows_correct_direction(flag_on):
    hint = _va.build_redo_hint(_verdict("edge_unbalanced:t→m"))
    # Both node ids appear.
    assert "m" in hint and "t" in hint
    # The hint shows the correct direction (m --> t), not just the
    # reported reversal.
    assert "m --> t" in hint or "m -->" in hint


def test_step_order_inverted_hint_explains_dependency(flag_on):
    hint = _va.build_redo_hint(_verdict("step_order_inverted:2→1"))
    assert "2" in hint and "1" in hint
    # Hint must explain the dependency direction.
    assert "depends on" in hint.lower() or "forward" in hint.lower()


def test_missing_technique_label_hint_names_the_kind(flag_on):
    hint = _va.build_redo_hint(_verdict("missing_technique_label:push"))
    assert "push" in hint
    assert "<text>" in hint or "text" in hint.lower()


# ── Flag-off falls back to the generic hint ────────────────────────────────

def test_flag_off_spec_grounded_returns_generic_hint(flag_off):
    hint = _va.build_redo_hint(_verdict("spec_grounded:Filler rod"))
    # The new targeted branch must not fire — generic fallback hits.
    assert "Filler rod" not in hint
    assert "Verifier" in hint or "grounded" in hint.lower()


def test_flag_off_invalid_polarity_returns_generic_hint(flag_off):
    hint = _va.build_redo_hint(_verdict("invalid_polarity:DCEN_vs_DCEP"))
    assert "DCEP" not in hint and "DCEN" not in hint


def test_flag_off_edge_unbalanced_returns_generic_hint(flag_off):
    hint = _va.build_redo_hint(_verdict("edge_unbalanced:t→m"))
    # Generic hint doesn't name the edge endpoints.
    assert "m --> t" not in hint


# ── Existing hints are untouched ──────────────────────────────────────────

def test_existing_component_not_grounded_still_works(flag_on):
    """Z-8 must not regress W-11's targeted hint."""
    hint = _va.build_redo_hint(_verdict("component_not_grounded:Filler rod"))
    # W-11 hint fires (before Z-8 check) because component_not_grounded
    # is matched earlier in the hint dispatcher.
    assert "Filler rod" in hint
    assert "evidence" in hint.lower() or "CHUNKS" in hint


def test_existing_ungrounded_spans_hint_still_works(flag_on):
    v = Verification(
        action=VerdictAction.REDO,
        grounded=False, safety_ok=True,
        ungrounded_spans=["25 %", "115 a"], missing_safety_notes=[],
        reason="ungrounded_numeric_spans", source="rule", latency_ms=0,
    )
    hint = _va.build_redo_hint(v)
    assert "25 %" in hint
    assert "ungrounded" in hint.lower()


def test_existing_shape_mismatch_hint_still_works(flag_on):
    hint = _va.build_redo_hint(_verdict("artifact_shape_mismatch:calculator"))
    assert "calculator" in hint
    assert "shape" in hint.lower() or "OutputType" in hint


# ── Unknown code falls through to generic ─────────────────────────────────

def test_unknown_reason_returns_generic_hint(flag_on):
    """A reason code we haven't added a branch for must fall through
    to the generic fallback — no crash, no empty hint."""
    hint = _va.build_redo_hint(_verdict("weird_unknown_code:blah"))
    assert isinstance(hint, str)
    assert len(hint) > 10
