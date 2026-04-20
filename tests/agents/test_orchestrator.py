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


def test_response_event_carries_answer_text(fake_retrieve, fake_llm):
    """TOKEN summary event must expose answer_text so the web client can
    populate its text part without a history round-trip.

    Regression: pre-fix the frontend rendered a blank DoneVariant until
    the user reloaded the page because ``_response_event_payload`` never
    included the answer body.
    """
    fake_llm({
        "answer_text": "The rated output is 200 A at 25% duty cycle.",
        "citations": [{"page": 7, "section": "Specs"}],
        "artifact_payload": None,
        "confidence_band": "high",
    })
    result = orch.run_turn("What is the MIG duty cycle at 200 A on 240 VAC?", document_id="d")
    token_ev = next(e for e in result.events if e.type == EventType.TOKEN)
    assert token_ev.payload.get("answer_text") == "The rated output is 200 A at 25% duty cycle."


def test_artifact_event_carries_answer_text(fake_retrieve, fake_llm):
    """ARTIFACT summary event must ALSO carry answer_text.

    A turn that produces both an artifact and prose used to drop the
    prose at the wire boundary — the artifact rendered but the body was
    blank until reload.
    """
    fake_llm(_fake_response())
    result = orch.run_turn("What is the MIG duty cycle at 200 A on 240 VAC?", document_id="d")
    artifact_ev = next(e for e in result.events if e.type == EventType.ARTIFACT)
    assert isinstance(artifact_ev.payload.get("answer_text"), str)
    assert len(artifact_ev.payload["answer_text"]) > 0


def test_artifact_event_content_is_dict_for_calculator(fake_retrieve, fake_llm):
    """Phase T — calculator / configurator / card artifacts must reach
    the SSE wire as dicts (canonical shape per docs/api.md §6.6).  The
    default fake response is a calculator-shaped artifact, which must
    survive the normaliser untouched."""
    fake_llm(_fake_response())
    result = orch.run_turn("What is the MIG duty cycle at 200 A on 240 VAC?", document_id="d")
    artifact_ev = next(e for e in result.events if e.type == EventType.ARTIFACT)
    artifact = artifact_ev.payload.get("artifact")
    assert artifact is not None
    assert artifact["artifact_type"] == "calculator"
    # Dict-shape variant — content stays a dict end-to-end.
    assert isinstance(artifact["content"], dict)


def test_artifact_event_content_is_string_for_flowchart(monkeypatch, fake_llm):
    """Phase T — flowchart / diagram / text artifacts must reach the
    wire as strings.  Pre-fix, Claude's ``{"mermaid": "..."}`` dict was
    being forwarded verbatim and the pydantic + Mermaid renderer both
    choked.  The normaliser unwraps the string so consumers only ever
    see the canonical shape."""
    # Local fixture: non-thin retrieval so the orchestrator reaches
    # the responder stage instead of short-circuiting on is_thin.
    from app.services.retrieval.types import RetrievalResult
    import app.services.retrieval.hybrid as hybrid
    chunks = [
        RetrievalResult(
            chunk_id=f"c{i}", chunk_type="text", page_number=10 + i,
            section_heading="Setup", text=f"chunk {i} setup text",
            image_path=None, rrf_score=0.15, semantic_rank=i, lexical_rank=None,
        )
        for i in range(5)
    ]
    monkeypatch.setattr(hybrid, "retrieve", lambda **kw: list(chunks))

    fake_llm({
        "answer_text": "Follow the steps below.",
        "citations": [{"page": 30, "section": "Setup"}],
        "artifact_payload": {"mermaid": "flowchart TD; A[Unbox]-->B[Power]"},
        "confidence_band": "high",
    })
    # Phase R-4's setup.flowchart rule catches "step-by-step welder".
    result = orch.run_turn(
        "Give me a step-by-step flowchart for setting up the welder.",
        document_id="d",
    )
    artifact_ev = next(e for e in result.events if e.type == EventType.ARTIFACT)
    artifact = artifact_ev.payload.get("artifact")
    assert artifact is not None
    assert artifact["artifact_type"] == "flowchart"
    # Canonical shape — string, not a dict wrapper.
    assert isinstance(artifact["content"], str)
    assert artifact["content"].startswith("flowchart TD")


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
    """Phase R-3 contract: when the LLM path fails every call, the
    responder falls back and the orchestrator surfaces it as an
    EventType.ERROR followed by DONE.  ``result.response`` is None
    because no real answer was produced; the frontend renders
    ErrorBlock + Retry instead of the canned paragraph."""
    fake_llm(lambda *a, **k: None)  # all calls return None → Responder falls back
    result = orch.run_turn("What is the MIG duty cycle at 200 A?", document_id="d")
    assert result.response is None
    types_ = [e.type for e in result.events]
    assert EventType.ERROR in types_
    assert types_[-1] == EventType.DONE
    # No TOKEN/ARTIFACT/VERDICT — the fallback is intercepted before those.
    assert EventType.TOKEN not in types_
    assert EventType.ARTIFACT not in types_
    assert EventType.VERDICT not in types_
