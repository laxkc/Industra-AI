"""Tests for app.schemas.agent — contracts, enums, fallbacks."""

from __future__ import annotations

import pytest

from app.schemas.agent import (
    Citation,
    Evidence,
    EvidenceChunk,
    EvidenceDataHit,
    EventType,
    FinalEvent,
    Intent,
    OutputType,
    Plan,
    Response,
    ToolCall,
    fallback_plan,
    fallback_response,
)


# ── Enums ────────────────────────────────────────────────────────────────────

def test_intent_enum_values():
    assert Intent.TROUBLESHOOTING.value == "troubleshooting"
    assert Intent.DUTY_CYCLE.value == "duty_cycle"
    assert len(list(Intent)) == 7


def test_output_type_enum_values():
    assert OutputType.CALCULATOR.value == "calculator"
    assert OutputType.CLARIFICATION.value == "clarification"
    assert OutputType.TABLE.value == "table"
    # Phase W-7 split DIAGRAM → DIAGRAM_STRUCTURAL + DIAGRAM_SPATIAL
    # while keeping DIAGRAM for deprecation.  Count: 8 (V) + 2 (W-7) = 10.
    assert OutputType.DIAGRAM_STRUCTURAL.value == "diagram_structural"
    assert OutputType.DIAGRAM_SPATIAL.value == "diagram_spatial"
    assert len(list(OutputType)) == 10


def test_event_type_enum_values():
    assert EventType.PLAN.value == "plan"
    assert EventType.DONE.value == "done"


# ── Plan ────────────────────────────────────────────────────────────────────

def test_plan_to_dict_roundtrip():
    p = Plan(
        intent=Intent.SAFETY, output_type=OutputType.TEXT,
        skill="safety.md", confidence=0.9,
        tool_calls=[ToolCall(tool="retrieve_chunks", args={"question": "q"}, parallel=True)],
        query_expansions=["q", "q alt"],
        raw_question="q",
    )
    d = p.to_dict()
    assert d["intent"] == "safety"
    assert d["output_type"] == "text"
    assert d["skill"] == "safety.md"
    assert d["confidence"] == 0.9
    assert d["tool_calls"][0]["tool"] == "retrieve_chunks"
    assert d["query_expansions"] == ["q", "q alt"]
    assert d["needs_clarification"] is False


def test_fallback_plan_defaults():
    p = fallback_plan("hello world")
    assert p.intent == Intent.GENERAL
    assert p.output_type == OutputType.TEXT
    assert p.skill == "general.md"
    assert len(p.tool_calls) == 1 and p.tool_calls[0].tool == "retrieve_chunks"
    assert p.source.startswith("fallback")


def test_fallback_plan_empty_question_still_safe():
    p = fallback_plan("")
    assert p.intent == Intent.GENERAL
    assert p.query_expansions == []


# ── Evidence ────────────────────────────────────────────────────────────────

def test_evidence_is_thin_when_empty():
    assert Evidence().is_thin()


def test_evidence_not_thin_when_data_hits_present():
    e = Evidence(
        data_hits=[EvidenceDataHit(tool="run_calculator", payload={"x": 1})]
    )
    assert not e.is_thin()


def test_evidence_is_thin_when_chunks_below_threshold():
    e = Evidence(
        chunks=[EvidenceChunk(
            chunk_id="c1", chunk_type="text", page_number=1,
            section_heading="s", text="t", rrf_score=0.01,
        )]
    )
    assert e.is_thin()


def test_evidence_to_dict_is_json_like():
    e = Evidence(
        chunks=[EvidenceChunk(
            chunk_id="c1", chunk_type="text", page_number=1,
            section_heading="s", text="t", rrf_score=0.5,
        )],
        data_hits=[EvidenceDataHit(tool="t", payload={"a": 1})],
    )
    d = e.to_dict()
    assert "chunks" in d and "data_hits" in d
    assert d["chunks"][0]["chunk_id"] == "c1"


# ── Response ────────────────────────────────────────────────────────────────

def test_response_to_dict():
    r = Response(
        answer_text="text",
        citations=[Citation(page=7, section="Specs")],
        confidence_band="high",
    )
    d = r.to_dict()
    assert d["answer_text"] == "text"
    assert d["citations"][0]["page"] == 7
    assert d["confidence_band"] == "high"


def test_fallback_response_is_low_confidence():
    r = fallback_response()
    assert r.confidence_band == "low"
    assert r.skill_used == "fallback"
    assert "couldn't produce" in r.answer_text


def test_fallback_response_carries_citations():
    cites = [Citation(page=1, section="s"), Citation(page=2, section="s")]
    r = fallback_response(citations=cites)
    assert len(r.citations) == 2


# ── FinalEvent ──────────────────────────────────────────────────────────────

def test_final_event_to_dict():
    e = FinalEvent(type=EventType.PLAN, payload={"x": 1})
    d = e.to_dict()
    assert d == {"type": "plan", "payload": {"x": 1}}
