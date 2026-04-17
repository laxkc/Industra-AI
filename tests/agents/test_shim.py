"""Tests for app.agents.shim — legacy-endpoint override gate."""

from __future__ import annotations

import pytest

from app.agents import shim


class FakeLegacyAnswer:
    def __init__(self):
        self.answer = "LEGACY ANSWER"
        self.pages_cited = [1]
        self.sections_cited = ["Legacy Section"]
        self.confidence = "medium"


def _orch_response_happy():
    return {
        "answer_text": "ORCHESTRATOR ANSWER 25%",
        "citations": [{"page": 7, "section": "Specifications — MIG", "chunk_id": "c1"}],
        "artifact_payload": {"duty_cycle_percent": 25},
        "safety_notes": [],
        "confidence_band": "high",
        "unresolved": [],
    }


@pytest.fixture
def set_cfg(monkeypatch):
    """Mutate config flags and restore defaults on teardown."""
    import app.config as cfg
    snapshot = (
        cfg.AGENT_ORCHESTRATOR_ENABLED,
        cfg.AGENT_ORCHESTRATOR_MODE,
        cfg.AGENT_ENFORCE_MIN_CONFIDENCE,
    )

    def _apply(**kw):
        for k, v in kw.items():
            setattr(cfg, k, v)

    yield _apply

    cfg.AGENT_ORCHESTRATOR_ENABLED = snapshot[0]
    cfg.AGENT_ORCHESTRATOR_MODE = snapshot[1]
    cfg.AGENT_ENFORCE_MIN_CONFIDENCE = snapshot[2]


def test_flag_off_returns_legacy(fake_retrieve, fake_llm, set_cfg):
    fake_llm(_orch_response_happy())
    set_cfg(AGENT_ORCHESTRATOR_ENABLED=False)
    result = shim.maybe_override(
        question="What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d",
        legacy_answer_obj=FakeLegacyAnswer(),
    )
    assert result.source == "legacy"
    assert result.answer_text == "LEGACY ANSWER"
    assert result.orchestrator_plan is None
    assert result.orchestrator_response is None


def test_shadow_mode_runs_orchestrator_but_keeps_legacy(fake_retrieve, fake_llm, set_cfg):
    fake_llm(_orch_response_happy())
    set_cfg(AGENT_ORCHESTRATOR_ENABLED=True, AGENT_ORCHESTRATOR_MODE="shadow")
    result = shim.maybe_override(
        question="What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d",
        legacy_answer_obj=FakeLegacyAnswer(),
    )
    assert result.source == "legacy"
    assert result.answer_text == "LEGACY ANSWER"
    # But the orchestrator's Plan and Response were captured
    assert result.orchestrator_plan is not None
    assert result.orchestrator_response is not None
    assert result.orchestrator_plan["intent"] == "duty_cycle"


def test_enforce_mode_high_confidence_overrides(fake_retrieve, fake_llm, set_cfg):
    fake_llm(_orch_response_happy())
    set_cfg(
        AGENT_ORCHESTRATOR_ENABLED=True,
        AGENT_ORCHESTRATOR_MODE="enforce",
        AGENT_ENFORCE_MIN_CONFIDENCE=0.6,
    )
    result = shim.maybe_override(
        question="What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d",
        legacy_answer_obj=FakeLegacyAnswer(),
    )
    assert result.source == "orchestrator"
    assert "ORCHESTRATOR" in result.answer_text or "25%" in result.answer_text
    assert result.pages_cited == [7]
    assert result.artifact is not None
    assert result.artifact["artifact_type"] == "calculator"


def test_enforce_mode_low_confidence_keeps_legacy(fake_retrieve, fake_llm, set_cfg):
    fake_llm(_orch_response_happy())
    set_cfg(
        AGENT_ORCHESTRATOR_ENABLED=True,
        AGENT_ORCHESTRATOR_MODE="enforce",
        AGENT_ENFORCE_MIN_CONFIDENCE=0.99,  # above rule-match confidence (0.85)
    )
    result = shim.maybe_override(
        question="What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d",
        legacy_answer_obj=FakeLegacyAnswer(),
    )
    assert result.source == "legacy"


def test_enforce_mode_fallback_responder_keeps_legacy(fake_retrieve, fake_llm, set_cfg):
    fake_llm(lambda *a, **k: None)  # Responder falls back
    set_cfg(
        AGENT_ORCHESTRATOR_ENABLED=True,
        AGENT_ORCHESTRATOR_MODE="enforce",
        AGENT_ENFORCE_MIN_CONFIDENCE=0.1,
    )
    result = shim.maybe_override(
        question="What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d",
        legacy_answer_obj=FakeLegacyAnswer(),
    )
    assert result.source == "legacy"


def test_clarification_path_stays_legacy_in_phase3(fake_retrieve, fake_llm, set_cfg):
    fake_llm(_orch_response_happy())
    set_cfg(AGENT_ORCHESTRATOR_ENABLED=True, AGENT_ORCHESTRATOR_MODE="enforce")
    result = shim.maybe_override(
        question="xx",
        document_id="d",
        legacy_answer_obj=FakeLegacyAnswer(),
    )
    # Short question triggers clarification in the Planner → no Response →
    # shim keeps legacy (Phase 4 will render the ClarificationCard).
    assert result.source == "legacy"
    assert result.orchestrator_plan["needs_clarification"] is True


def test_orchestrator_exception_falls_back(monkeypatch, set_cfg, fake_retrieve):
    """If run_turn raises, the shim must not let the exception propagate."""
    set_cfg(AGENT_ORCHESTRATOR_ENABLED=True, AGENT_ORCHESTRATOR_MODE="shadow")

    import app.agents.orchestrator as orch
    def _boom(*a, **kw):
        raise RuntimeError("kaboom")
    monkeypatch.setattr(orch, "run_turn", _boom)

    result = shim.maybe_override(
        question="What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d",
        legacy_answer_obj=FakeLegacyAnswer(),
    )
    assert result.source == "legacy"
    assert result.answer_text == "LEGACY ANSWER"


def test_shim_result_artifact_dict_shape(fake_retrieve, fake_llm, set_cfg):
    fake_llm(_orch_response_happy())
    set_cfg(
        AGENT_ORCHESTRATOR_ENABLED=True,
        AGENT_ORCHESTRATOR_MODE="enforce",
        AGENT_ENFORCE_MIN_CONFIDENCE=0.6,
    )
    result = shim.maybe_override(
        question="What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d",
        legacy_answer_obj=FakeLegacyAnswer(),
    )
    assert result.artifact is not None
    for k in ("artifact_type", "content", "title"):
        assert k in result.artifact
