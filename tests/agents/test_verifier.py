"""Tests for app.agents.verifier_agent."""

from __future__ import annotations

import pytest

from app.agents import verifier_agent as ver
from app.schemas.agent import (
    Citation,
    Evidence,
    EvidenceChunk,
    EvidenceDataHit,
    Intent,
    OutputType,
    Plan,
    Response,
    VerdictAction,
)


# ── Helpers ──────────────────────────────────────────────────────────────────

def mk_plan(intent: Intent = Intent.DUTY_CYCLE) -> Plan:
    return Plan(intent=intent, output_type=OutputType.CALCULATOR,
                skill="duty_cycle.md", confidence=0.9)


def mk_ev_grounded():
    return Evidence(
        chunks=[EvidenceChunk("c1", "text", 7, "Specs",
                              "duty cycle at 200 A is 25% on 240 VAC", 0.1)],
        data_hits=[EvidenceDataHit(
            tool="run_calculator",
            payload={"duty_cycle_percent": 25, "current_amps": 200},
            source_pages=[7], source_sections=["Specs"],
        )],
    )


def mk_resp(answer: str) -> Response:
    return Response(answer_text=answer,
                    citations=[Citation(page=7, section="Specs")],
                    confidence_band="high")


# ── Grounding ───────────────────────────────────────────────────────────────

def test_grounded_answer_accepts():
    v = ver.verify(mk_resp("At 200 A, duty cycle is 25%."),
                   mk_ev_grounded(), mk_plan())
    assert v.action == VerdictAction.ACCEPT
    assert v.grounded and v.safety_ok


def test_ungrounded_numeric_triggers_redo_on_first_attempt():
    v = ver.verify(mk_resp("At 500 A, duty cycle is 40%."),
                   mk_ev_grounded(), mk_plan(),
                   redo_attempt=0, max_redos=1)
    assert v.action == VerdictAction.REDO
    assert len(v.ungrounded_spans) >= 1


def test_ungrounded_after_max_redos_accepts_with_low_confidence():
    v = ver.verify(mk_resp("At 500 A, duty cycle is 40%."),
                   mk_ev_grounded(), mk_plan(),
                   redo_attempt=1, max_redos=1)
    assert v.action == VerdictAction.ACCEPT
    assert "after_max_redos" in v.reason


def test_thin_evidence_returns_clarify():
    v = ver.verify(mk_resp("some answer"),
                   Evidence(), mk_plan())
    assert v.action == VerdictAction.CLARIFY


def test_chunk_text_grounds_when_no_data_hit():
    """When the numeric value appears in a chunk text, grounding passes."""
    ev = Evidence(chunks=[
        EvidenceChunk("c1", "text", 1, "s", "The machine runs 115 A continuously.", 0.1),
    ])
    v = ver.verify(mk_resp("The machine runs 115 A continuously."),
                   ev, mk_plan())
    assert v.action == VerdictAction.ACCEPT


def test_integer_and_float_variants_grounded():
    ev = mk_ev_grounded()
    v = ver.verify(mk_resp("At 200 A, duty cycle is 25.0%."), ev, mk_plan())
    # 25.0% and 25% should both be grounded (25 token is in data hits)
    assert v.action == VerdictAction.ACCEPT


# ── Safety ──────────────────────────────────────────────────────────────────

def _safety_ev():
    return Evidence(
        chunks=[EvidenceChunk("c1", "text", 3, "Fume",
                              "some chunk text about fume", 0.5)],
        data_hits=[EvidenceDataHit(
            tool="lookup_safety",
            payload={"text_verbatim": "INHALATION HAZARD: Welding fumes are toxic."},
            source_pages=[3], source_sections=["Fume"],
        )],
    )


def test_safety_verbatim_in_answer_text_accepts():
    resp = Response(answer_text="INHALATION HAZARD: Welding fumes are toxic. Use a respirator.",
                    citations=[Citation(page=3, section="Fume")], confidence_band="high")
    v = ver.verify(resp, _safety_ev(), mk_plan(intent=Intent.SAFETY))
    assert v.action == VerdictAction.ACCEPT


def test_safety_verbatim_in_safety_notes_also_accepts():
    resp = Response(answer_text="Use a respirator.",
                    citations=[Citation(page=3, section="Fume")], confidence_band="high",
                    safety_notes=["INHALATION HAZARD: Welding fumes are toxic."])
    v = ver.verify(resp, _safety_ev(), mk_plan(intent=Intent.SAFETY))
    assert v.action == VerdictAction.ACCEPT


def test_safety_paraphrased_blocks():
    resp = Response(
        answer_text="Welding fumes are toxic and you should use ventilation and respirators.",
        citations=[Citation(page=3, section="Fume")], confidence_band="high",
    )
    v = ver.verify(resp, _safety_ev(), mk_plan(intent=Intent.SAFETY))
    assert v.action == VerdictAction.BLOCK
    assert len(v.missing_safety_notes) >= 1


def test_non_safety_intent_skips_safety_check():
    resp = Response(answer_text="some unrelated answer",
                    citations=[Citation(page=3, section="Fume")], confidence_band="high")
    v = ver.verify(resp, _safety_ev(), mk_plan(intent=Intent.GENERAL))
    assert v.safety_ok  # passes because non-safety intent


def test_safety_sensitive_intents_include_duty_cycle_and_setup():
    # Sanity check the set — changes to this set should be visible in tests.
    assert Intent.SAFETY in ver.SAFETY_SENSITIVE_INTENTS
    assert Intent.DUTY_CYCLE in ver.SAFETY_SENSITIVE_INTENTS
    assert Intent.SETUP in ver.SAFETY_SENSITIVE_INTENTS
    assert Intent.GENERAL not in ver.SAFETY_SENSITIVE_INTENTS


# ── Decision logic ──────────────────────────────────────────────────────────

def test_decision_prioritises_safety_over_grounding():
    # Evidence has a safety requirement AND the answer contains ungrounded numbers —
    # but safety_ok=False must trump grounded=False.  The decision matrix
    # returns BLOCK regardless of grounding state.
    action, reason = ver._decide_action(
        grounded=False, ungrounded_spans=["500 a"],
        safety_ok=False, evidence_is_thin=False,
        redo_attempt=0, max_redos=1,
    )
    assert action == VerdictAction.BLOCK


def test_decision_thin_evidence_beats_redo():
    action, reason = ver._decide_action(
        grounded=False, ungrounded_spans=["x"],
        safety_ok=True, evidence_is_thin=True,
        redo_attempt=0, max_redos=1,
    )
    assert action == VerdictAction.CLARIFY


# ── Hint builder ────────────────────────────────────────────────────────────

def test_redo_hint_lists_ungrounded_spans():
    from app.schemas.agent import Verification
    v = Verification(action=VerdictAction.REDO, grounded=False, safety_ok=True,
                     ungrounded_spans=["500 a", "40 %"])
    hint = ver.build_redo_hint(v)
    assert "500 a" in hint or "500" in hint
    assert "ungrounded" in hint.lower()


def test_redo_hint_mentions_safety_when_missing():
    from app.schemas.agent import Verification
    v = Verification(action=VerdictAction.BLOCK, grounded=True, safety_ok=False,
                     missing_safety_notes=["WARNING: hot surfaces"])
    hint = ver.build_redo_hint(v)
    assert "safety" in hint.lower() or "verbatim" in hint.lower()


# ── Exception handling ──────────────────────────────────────────────────────

def test_internal_exception_falls_back_to_unavailable(monkeypatch):
    import app.agents.verifier_agent as va
    def _boom(*a, **kw):
        raise RuntimeError("kaboom")
    monkeypatch.setattr(va, "_grounding_check", _boom)

    v = ver.verify(mk_resp("x"), mk_ev_grounded(), mk_plan())
    assert v.action == VerdictAction.ACCEPT   # fallback maps to ACCEPT
    assert v.source == "fallback"
    assert "exception" in v.reason


def test_latency_ms_recorded():
    v = ver.verify(mk_resp("At 200 A, duty cycle is 25%."),
                   mk_ev_grounded(), mk_plan())
    assert v.latency_ms >= 0
