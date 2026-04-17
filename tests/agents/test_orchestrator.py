"""Tests for app.agents.orchestrator."""

from __future__ import annotations

import pytest

from app.agents import orchestrator as orch
from app.schemas.agent import EventType


def _fake_response():
    return {
        "answer_text": "At 200 A on 240 VAC, the MIG duty cycle is 25%.",
        "citations": [{"page": 7, "section": "Specs", "chunk_id": "c1"}],
        "artifact_payload": {"duty_cycle_percent": 25},
        "safety_notes": [],
        "confidence_band": "high",
        "unresolved": [],
    }


def test_happy_path_emits_full_event_sequence(fake_retrieve, fake_llm):
    fake_llm(_fake_response())
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="doc-1",
    )
    assert result.response is not None
    event_types = [e.type for e in result.events]
    for expected in (EventType.PLAN, EventType.TOOL_START, EventType.TOOL_END,
                     EventType.EVIDENCE, EventType.DONE):
        assert expected in event_types, f"missing {expected}"


def test_plan_event_includes_intent_and_skill(fake_retrieve, fake_llm):
    fake_llm(_fake_response())
    result = orch.run_turn("What is the MIG duty cycle at 200 A on 240 VAC?", document_id="d")
    plan_event = next(e for e in result.events if e.type == EventType.PLAN)
    assert plan_event.payload["intent"] == "duty_cycle"
    assert plan_event.payload["skill"] == "duty_cycle.md"
    assert plan_event.payload["output_type"] == "calculator"


def test_tool_start_event_per_plan_tool(fake_retrieve, fake_llm):
    fake_llm(_fake_response())
    result = orch.run_turn("What is the MIG duty cycle at 200 A on 240 VAC?", document_id="d")
    starts = [e for e in result.events if e.type == EventType.TOOL_START]
    assert len(starts) == len(result.plan.tool_calls)


def test_evidence_event_payload_has_counts(fake_retrieve, fake_llm):
    fake_llm(_fake_response())
    result = orch.run_turn("What is the MIG duty cycle at 200 A on 240 VAC?", document_id="d")
    ev_event = next(e for e in result.events if e.type == EventType.EVIDENCE)
    assert "chunks" in ev_event.payload
    assert "data_hits" in ev_event.payload
    assert ev_event.payload["chunks"] >= 1


def test_artifact_event_when_payload_present(fake_retrieve, fake_llm):
    fake_llm(_fake_response())
    result = orch.run_turn("What is the MIG duty cycle at 200 A on 240 VAC?", document_id="d")
    types_ = [e.type for e in result.events]
    assert EventType.ARTIFACT in types_


def test_token_event_when_no_artifact(fake_retrieve, fake_llm):
    fake_llm({
        "answer_text": "Plain text answer.",
        "citations": [{"page": 7, "section": "s"}],
        "artifact_payload": None,
        "confidence_band": "medium",
    })
    result = orch.run_turn("What is the MIG duty cycle at 200 A on 240 VAC?", document_id="d")
    types_ = [e.type for e in result.events]
    assert EventType.TOKEN in types_
    assert EventType.ARTIFACT not in types_


def test_clarification_short_circuit(fake_retrieve, fake_llm):
    fake_llm(_fake_response())
    result = orch.run_turn("xx", document_id="d")
    assert result.emitted_clarification
    assert result.response is None
    types_ = [e.type for e in result.events]
    assert EventType.CLARIFICATION in types_
    # No ARTIFACT/TOKEN/EVIDENCE should be emitted after clarification.
    assert EventType.EVIDENCE not in types_


def test_done_event_always_final(fake_retrieve, fake_llm):
    fake_llm(_fake_response())
    result = orch.run_turn("What is the MIG duty cycle at 200 A on 240 VAC?", document_id="d")
    assert result.events[-1].type == EventType.DONE


def test_empty_question_produces_fallback_plan(fake_retrieve, fake_llm):
    fake_llm(_fake_response())
    result = orch.run_turn("", document_id="d")
    assert result.plan.source.startswith("fallback")


def test_turn_result_duration_set(fake_retrieve, fake_llm):
    fake_llm(_fake_response())
    result = orch.run_turn("What is the MIG duty cycle at 200 A?", document_id="d")
    assert result.duration_ms >= 0


def test_broken_llm_still_returns_done(fake_retrieve, fake_llm):
    fake_llm(lambda *a, **k: None)  # all calls return None → Responder falls back
    result = orch.run_turn("What is the MIG duty cycle at 200 A?", document_id="d")
    assert result.response is not None
    assert result.response.skill_used == "fallback"
    assert result.events[-1].type == EventType.DONE
