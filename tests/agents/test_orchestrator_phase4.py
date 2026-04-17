"""Phase 4 integration tests for app.agents.orchestrator."""

from __future__ import annotations

import pytest

from app.agents import orchestrator as orch, _circuit_breaker, _cache
from app.schemas.agent import EventType, VerdictAction


@pytest.fixture(autouse=True)
def enable_verifier(monkeypatch):
    """Turn on VERIFIER_ENABLED for every test in this file."""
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


def _canonical_response():
    return {
        "answer_text": "At 200 A on 240 VAC, the MIG duty cycle is 25%.",
        "citations": [{"page": 7, "section": "Specs", "chunk_id": "c1"}],
        "artifact_payload": {"duty_cycle_percent": 25},
        "safety_notes": [],
        "confidence_band": "high",
        "unresolved": [],
    }


def test_verdict_event_emitted_for_grounded_answer(fake_retrieve, fake_llm):
    fake_llm(_canonical_response())
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s1",
    )
    types_ = [e.type for e in result.events]
    assert EventType.VERDICT in types_
    assert result.verification is not None
    assert result.verification.action == VerdictAction.ACCEPT


def test_redo_path_emits_redo_event(fake_retrieve, fake_llm):
    # First call returns an ungrounded answer; second call corrects it.
    state = {"n": 0}
    def _fn(*a, **kw):
        state["n"] += 1
        if state["n"] == 1:
            return {
                "answer_text": "At 500 A, duty cycle is 40%.",
                "citations": [{"page": 7, "section": "Specs"}],
                "confidence_band": "high",
                "artifact_payload": None,
            }
        return _canonical_response()

    fake_llm(_fn)
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s2",
    )
    types_ = [e.type for e in result.events]
    assert EventType.REDO in types_
    assert "25%" in result.response.answer_text
    assert state["n"] >= 2


def test_block_path_emits_block_event_and_replaces_answer(monkeypatch, fake_llm):
    # Paraphrased safety response + evidence carrying a verbatim safety callout.
    def _para(*a, **kw):
        return {
            "answer_text": "Welding fumes are toxic and you should use ventilation.",
            "citations": [{"page": 3, "section": "Fume"}],
            "confidence_band": "high", "artifact_payload": None,
        }
    fake_llm(_para)

    # Override fake_retrieve to return fume-related chunks so data_layer
    # produces a lookup_safety hit.
    import app.services.retrieval.hybrid as hybrid
    from app.services.retrieval.types import RetrievalResult
    monkeypatch.setattr(hybrid, "retrieve", lambda **kw: [
        RetrievalResult("sc1", "text", 3, "Fume", "fume context", None, 0.1, 1, None),
    ])

    result = orch.run_turn(
        "What are the dangers of fume exposure?",
        document_id="d", session_id="s_block",
    )
    types_ = [e.type for e in result.events]
    assert EventType.BLOCK in types_
    assert result.verification.action == VerdictAction.BLOCK
    assert result.response.skill_used == "verifier_block"
    # The safety-only response quotes the verbatim callout.
    assert "INHALATION" in result.response.answer_text.upper() or "HAZARD" in result.response.answer_text.upper()


def test_block_records_to_circuit_breaker(monkeypatch, fake_llm):
    def _para(*a, **kw):
        return {
            "answer_text": "Welding fumes are toxic.",
            "citations": [{"page": 3, "section": "Fume"}],
            "confidence_band": "high", "artifact_payload": None,
        }
    fake_llm(_para)
    import app.services.retrieval.hybrid as hybrid
    from app.services.retrieval.types import RetrievalResult
    monkeypatch.setattr(hybrid, "retrieve", lambda **kw: [
        RetrievalResult("sc1", "text", 3, "Fume", "fume context", None, 0.1, 1, None),
    ])
    orch.run_turn(
        "What are the dangers of fume exposure?",
        document_id="d", session_id="s_break",
    )
    assert _circuit_breaker.get_breaker().count("s_break") >= 1


def test_thin_evidence_short_circuits_to_clarify(monkeypatch, fake_llm):
    # Empty retrieval + a query that doesn't trigger the data layer router.
    import app.services.retrieval.hybrid as hybrid
    monkeypatch.setattr(hybrid, "retrieve", lambda **kw: [])
    fake_llm(_canonical_response())

    result = orch.run_turn("What is the product name?", document_id="d")
    types_ = [e.type for e in result.events]
    assert EventType.CLARIFICATION in types_
    assert result.response is None
    assert result.emitted_clarification


def test_verifier_disabled_skips_verdict(monkeypatch, fake_retrieve, fake_llm):
    import app.config as cfg
    monkeypatch.setattr(cfg, "VERIFIER_ENABLED", False)
    fake_llm(_canonical_response())

    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d",
    )
    types_ = [e.type for e in result.events]
    assert EventType.VERDICT not in types_
    assert result.verification is None
    assert result.response is not None


def test_budget_report_included_in_turn(fake_retrieve, fake_llm):
    fake_llm(_canonical_response())
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d",
    )
    assert result.budget is not None
    assert "stages" in result.budget
    stage_names = [s["name"] for s in result.budget["stages"]]
    assert "planner" in stage_names
    assert "retrieval" in stage_names


def test_cache_roundtrip_intent_when_enabled(monkeypatch, fake_retrieve, fake_llm):
    """When AGENT_CACHE_ENABLED=True the planner reads the intent cache on the
    second call with the same question."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "AGENT_CACHE_ENABLED", True)
    _cache.clear_all_for_tests()

    # Count planner invocations by spying
    from app.agents import planner as pl_mod
    call_count = {"n": 0}
    original = pl_mod.plan_query

    def _spy(*a, **kw):
        call_count["n"] += 1
        return original(*a, **kw)
    monkeypatch.setattr(pl_mod, "plan_query", _spy)

    fake_llm(_canonical_response())

    orch.run_turn("What is the MIG duty cycle at 200 A on 240 VAC?", document_id="d")
    orch.run_turn("What is the MIG duty cycle at 200 A on 240 VAC?", document_id="d")
    # Second call should hit the intent cache and skip plan_query.
    assert call_count["n"] == 1


def test_done_event_always_final(fake_retrieve, fake_llm):
    fake_llm(_canonical_response())
    result = orch.run_turn("What is the MIG duty cycle at 200 A on 240 VAC?",
                            document_id="d")
    assert result.events[-1].type == EventType.DONE
