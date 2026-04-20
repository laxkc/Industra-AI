"""Phase V-6 — Deterministic event-order contract.

The orchestrator's SSE event stream feeds the frontend reducer, which
relies on event order for status transitions (planning → streaming →
verifying → done) and for the late-arriving artifact / verdict cleanup.
A regression that swapped the order of, say, EVIDENCE and TOKEN would
break the UI without breaking any single-event test.

This test pins the canonical happy-path order so a future refactor
sees the contract change before the UI does.

Documented under docs/api.md §8.5.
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


def _grounded_response():
    return {
        "answer_text": "At 200 A on 240 VAC, the MIG duty cycle is 25%.",
        "citations": [{"page": 7, "section": "Specs", "chunk_id": "c1"}],
        "artifact_payload": {"duty_cycle_percent": 25},
        "safety_notes": [],
        "confidence_band": "high",
        "unresolved": [],
    }


# ── Canonical happy-path order ──────────────────────────────────────────────

def test_event_order_is_deterministic_on_happy_path(fake_retrieve, fake_llm):
    """Pin the canonical order on a grounded turn that emits an artifact:

    PLAN → TOOL_START* → TOOL_END* → EVIDENCE → VERDICT → ARTIFACT → DONE

    (No CLARIFICATION, no REDO, no BLOCK on the happy path.)
    """
    fake_llm(_grounded_response())

    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-order-1",
    )

    types_ = [e.type for e in result.events]

    # Rather than literal-list-equality (which is brittle to tool-count
    # changes), assert a *partial* canonical sequence: each anchor must
    # appear and the relative order must hold.
    anchors = [
        EventType.PLAN,
        EventType.EVIDENCE,
        EventType.VERDICT,
        EventType.ARTIFACT,
        EventType.DONE,
    ]
    indices = [types_.index(a) for a in anchors]
    assert indices == sorted(indices), (
        f"Anchor order broken: expected {anchors}, got {types_}"
    )

    # TOOL_START / TOOL_END must come between PLAN and EVIDENCE.
    plan_i = types_.index(EventType.PLAN)
    evidence_i = types_.index(EventType.EVIDENCE)
    for i, t in enumerate(types_):
        if t == EventType.TOOL_START or t == EventType.TOOL_END:
            assert plan_i < i < evidence_i, (
                f"{t.value} at index {i} is outside PLAN…EVIDENCE window"
            )

    # DONE is always last.
    assert types_[-1] == EventType.DONE


def test_no_clarification_or_redo_or_block_on_happy_path(fake_retrieve, fake_llm):
    """The happy-path event stream must NOT contain CLARIFICATION /
    REDO / BLOCK events — those are the failure-mode branches and a
    happy turn that emits one of them is a regression."""
    fake_llm(_grounded_response())

    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-order-2",
    )

    types_ = [e.type for e in result.events]
    assert EventType.CLARIFICATION not in types_
    assert EventType.REDO not in types_
    assert EventType.BLOCK not in types_
    assert EventType.ERROR not in types_


def test_done_event_carries_budget_payload(fake_retrieve, fake_llm):
    """The DONE event terminates every turn and must carry the budget
    report so the frontend can render the per-stage timing in the
    ThinkingTrail without a separate fetch."""
    fake_llm(_grounded_response())

    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-order-3",
    )

    done = result.events[-1]
    assert done.type == EventType.DONE
    assert "budget" in done.payload
    stages = done.payload["budget"].get("stages") or []
    stage_names = {s["name"] for s in stages}
    # The Plan / Retrieval / Verifier stages always run on the happy path.
    assert {"planner", "retrieval", "verifier"}.issubset(stage_names)
