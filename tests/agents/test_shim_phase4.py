"""Phase 4 shim tests — BLOCK always wins, verdict passed through."""

from __future__ import annotations

import pytest

from app.agents import shim, _circuit_breaker, _cache


class FakeLegacy:
    def __init__(self):
        self.answer = "LEGACY ANSWER"
        self.pages_cited = [1]
        self.sections_cited = ["legacy"]
        self.confidence = "medium"


@pytest.fixture
def flags(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "AGENT_ORCHESTRATOR_ENABLED", True)
    monkeypatch.setattr(cfg, "VERIFIER_ENABLED", True)
    monkeypatch.setattr(cfg, "VERIFIER_MAX_REDOS", 1)
    monkeypatch.setattr(cfg, "AGENT_CACHE_ENABLED", False)

    def _set(**kw):
        for k, v in kw.items():
            monkeypatch.setattr(cfg, k, v)
    return _set


@pytest.fixture(autouse=True)
def clean_state():
    _cache.set_client_for_tests(None)
    _cache.clear_all_for_tests()
    _circuit_breaker.set_breaker_for_tests(None)
    yield
    _cache.set_client_for_tests(None)
    _circuit_breaker.set_breaker_for_tests(None)


def _accept_response():
    return {
        "answer_text": "At 200 A on 240 VAC, the MIG duty cycle is 25%.",
        "citations": [{"page": 7, "section": "Specs"}],
        "artifact_payload": {"duty_cycle_percent": 25},
        "confidence_band": "high", "safety_notes": [], "unresolved": [],
    }


def _paraphrased_safety_response():
    return {
        "answer_text": "Welding fumes are toxic and you should use ventilation.",
        "citations": [{"page": 3, "section": "Fume"}],
        "confidence_band": "high", "artifact_payload": None,
    }


def test_shadow_mode_accept_serves_legacy(fake_retrieve, fake_llm, flags):
    flags(AGENT_ORCHESTRATOR_MODE="shadow")
    fake_llm(_accept_response())
    result = shim.maybe_override(
        question="What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", legacy_answer_obj=FakeLegacy(),
    )
    assert result.source == "legacy"
    assert result.answer_text == "LEGACY ANSWER"
    # Verdict is captured for logging.
    assert result.orchestrator_verdict is not None
    assert result.orchestrator_verdict["action"] == "accept"


def test_enforce_mode_accept_overrides_legacy(fake_retrieve, fake_llm, flags):
    flags(AGENT_ORCHESTRATOR_MODE="enforce", AGENT_ENFORCE_MIN_CONFIDENCE=0.6)
    fake_llm(_accept_response())
    result = shim.maybe_override(
        question="What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", legacy_answer_obj=FakeLegacy(),
    )
    assert result.source == "orchestrator"
    assert "25%" in result.answer_text
    assert result.orchestrator_verdict["action"] == "accept"


def test_block_in_shadow_mode_overrides(monkeypatch, fake_llm, flags):
    """Phase-4 rule: BLOCK always wins, regardless of mode."""
    flags(AGENT_ORCHESTRATOR_MODE="shadow")
    fake_llm(_paraphrased_safety_response())

    import app.services.retrieval.hybrid as hybrid
    from app.services.retrieval.types import RetrievalResult
    monkeypatch.setattr(hybrid, "retrieve", lambda **kw: [
        RetrievalResult("sc1", "text", 3, "Fume", "fume context", None, 0.1, 1, None),
    ])

    result = shim.maybe_override(
        question="What are the dangers of fume exposure?",
        document_id="d", legacy_answer_obj=FakeLegacy(),
    )
    assert result.source == "verifier_block"
    assert result.answer_text != "LEGACY ANSWER"
    # Verdict action is recorded for logging.
    assert result.orchestrator_verdict["action"] == "block"


def test_block_in_enforce_mode_overrides(monkeypatch, fake_llm, flags):
    flags(AGENT_ORCHESTRATOR_MODE="enforce", AGENT_ENFORCE_MIN_CONFIDENCE=0.6)
    fake_llm(_paraphrased_safety_response())
    import app.services.retrieval.hybrid as hybrid
    from app.services.retrieval.types import RetrievalResult
    monkeypatch.setattr(hybrid, "retrieve", lambda **kw: [
        RetrievalResult("sc1", "text", 3, "Fume", "fume context", None, 0.1, 1, None),
    ])
    result = shim.maybe_override(
        question="What are the dangers of fume exposure?",
        document_id="d", legacy_answer_obj=FakeLegacy(),
    )
    assert result.source == "verifier_block"
    assert result.confidence == "low"


def test_verifier_disabled_falls_back_to_phase3_logic(monkeypatch, fake_retrieve, fake_llm, flags):
    import app.config as cfg
    monkeypatch.setattr(cfg, "VERIFIER_ENABLED", False)
    flags(AGENT_ORCHESTRATOR_MODE="enforce", AGENT_ENFORCE_MIN_CONFIDENCE=0.6)
    fake_llm(_accept_response())
    result = shim.maybe_override(
        question="What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", legacy_answer_obj=FakeLegacy(),
    )
    # Orchestrator still runs; shim accepts because plan confidence is high.
    assert result.source == "orchestrator"
    # No verdict because verifier disabled.
    assert result.orchestrator_verdict is None


def test_shim_result_carries_verdict_in_shadow_mode(fake_retrieve, fake_llm, flags):
    flags(AGENT_ORCHESTRATOR_MODE="shadow")
    fake_llm(_accept_response())
    result = shim.maybe_override(
        question="What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", legacy_answer_obj=FakeLegacy(),
    )
    # Even in shadow mode (legacy served), the verdict dict is available
    # for logging / persistence.
    assert result.orchestrator_verdict is not None
    for key in ("action", "grounded", "safety_ok", "reason", "latency_ms"):
        assert key in result.orchestrator_verdict


def test_flag_off_does_not_run_verifier(fake_retrieve, fake_llm, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "AGENT_ORCHESTRATOR_ENABLED", False)
    fake_llm(_accept_response())
    result = shim.maybe_override(
        question="What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", legacy_answer_obj=FakeLegacy(),
    )
    assert result.source == "legacy"
    assert result.orchestrator_plan is None
    assert result.orchestrator_verdict is None
