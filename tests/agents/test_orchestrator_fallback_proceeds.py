"""Phase X-1 regression — fallback-sourced plans proceed instead of
clarifying.

Before X-1 the user-visible symptom was an infinite chip-prompt loop
on queries like *"How do I set up the welder for the first time?"*:
no rule matched → source=fallback → low confidence → matrix said
"ask" → chips shown → user answers → second turn also falls back →
matrix asks again → ...

This test pins the fix end-to-end: the orchestrator runs the full
pipeline on the exact repro query and emits NO clarification event.
"""

from __future__ import annotations

import pytest

from app.agents import orchestrator as orch
from app.agents import _cache, _circuit_breaker
from app.schemas.agent import EventType


@pytest.fixture(autouse=True)
def enable_verifier(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "VERIFIER_ENABLED", True)
    monkeypatch.setattr(cfg, "VERIFIER_MAX_REDOS", 1)
    monkeypatch.setattr(cfg, "AGENT_CACHE_ENABLED", False)
    yield


@pytest.fixture(autouse=True)
def fresh_caches():
    _cache.set_client_for_tests(None)
    _cache.clear_all_for_tests()
    _circuit_breaker.set_breaker_for_tests(None)
    yield
    _cache.set_client_for_tests(None)
    _circuit_breaker.set_breaker_for_tests(None)


def _general_response():
    """A general-skill response the responder would produce on a
    fallback turn."""
    return {
        "answer_text": (
            "First-time setup walkthrough: 1) unbox and verify contents; "
            "2) connect to 240 VAC input; 3) attach ground clamp; "
            "4) load wire and set tension; 5) strike a test arc."
        ),
        "citations": [{"page": 12, "section": "Setup", "chunk_id": "c0"}],
        "artifact_payload": None,
        "safety_notes": [],
        "confidence_band": "medium",
        "unresolved": [],
    }


def test_user_repro_query_does_not_loop_on_clarification(fake_retrieve, fake_llm):
    """The exact query from the bug report.

    Pre-X-1 this query emitted ``CLARIFICATION(planner_low_confidence)``
    because the no-rule-match path cascaded into a low-confidence
    fallback decision the clarify matrix treated as "ask".  X-1's
    fallback-proceed row lets the general skill answer instead.
    """
    fake_llm(_general_response())

    result = orch.run_turn(
        "How do I set up the welder for the first time?",
        document_id="d", session_id="s-x1-repro",
    )

    types_ = [e.type for e in result.events]
    # Most important assertion: no chip-prompt fires on this turn.
    assert EventType.CLARIFICATION not in types_, (
        f"Fallback query still clarifying; events={types_}"
    )
    # Turn completed with a response (prose via the general skill).
    assert result.response is not None
    assert len(result.response.answer_text) > 0


def test_chip_answer_turn_also_does_not_loop(fake_retrieve, fake_llm):
    """Simulates turn 2 of the user's repro — the free-prose chip
    answer, unconcatenated.  Even if X-6 (question composition)
    hadn't landed yet, the fallback bypass stops the loop from
    continuing past this point."""
    fake_llm(_general_response())

    result = orch.run_turn(
        "I'm using TIG. The material is mild steel. "
        "The material is 24 gauge. I'm on 240 VAC input.",
        document_id="d", session_id="s-x1-repro-2",
    )

    types_ = [e.type for e in result.events]
    assert EventType.CLARIFICATION not in types_


def test_planner_flagged_short_query_still_clarifies():
    """Regression guard: the existing planner-clarify path for genuinely-
    short / ambiguous queries is NOT affected by the fallback bypass.
    A 1-token query still triggers the planner's needs_clarification
    flag, which wins over fallback_proceed per the matrix."""
    result = orch.run_turn(
        "xx",  # too short — planner flags needs_clarification
        document_id="d", session_id="s-x1-short",
    )
    types_ = [e.type for e in result.events]
    assert EventType.CLARIFICATION in types_


def test_rule_matched_turn_unaffected_by_fallback_bypass(fake_retrieve, fake_llm):
    """Regression guard: a duty-cycle query routes to the duty_cycle
    rule (source="rule") and its clarify decision is computed without
    the fallback bypass — nothing about this test should diverge from
    pre-X-1 behavior."""
    fake_llm({
        "answer_text": "At 200 A on 240 VAC, the MIG duty cycle is 25%.",
        "citations": [{"page": 7, "section": "Specs", "chunk_id": "c1"}],
        "artifact_payload": {"duty_cycle_percent": 25},
        "safety_notes": [],
        "confidence_band": "high",
        "unresolved": [],
    })
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-x1-duty",
    )
    types_ = [e.type for e in result.events]
    assert EventType.CLARIFICATION not in types_
    # Turn still runs the verifier + emits an artifact.
    assert EventType.VERDICT in types_
    assert EventType.ARTIFACT in types_
