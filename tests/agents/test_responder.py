"""Tests for app.agents.responder."""

from __future__ import annotations

import pytest

from app.agents import _llm, planner as pl, responder as rp, retrieval_agent as ra


def _canonical_tool_use_response():
    return {
        "answer_text": "At 200 A on 240 VAC, the MIG duty cycle is 25%.",
        "citations": [{"page": 7, "section": "Specifications — MIG", "chunk_id": "c1"}],
        "artifact_payload": {"duty_cycle_percent": 25, "rest_minutes": 7.5},
        "safety_notes": [],
        "confidence_band": "high",
        "unresolved": [],
    }


def test_happy_path_returns_structured_response(fake_retrieve, fake_llm):
    fake_llm(_canonical_tool_use_response())
    plan = pl.plan_query("What is the MIG duty cycle at 200 A on 240 VAC?")
    ev = ra.gather_evidence(plan, document_id="doc-1")
    resp = rp.respond(plan, ev)

    assert "25%" in resp.answer_text
    assert resp.citations[0].page == 7
    assert resp.confidence_band == "high"
    assert resp.artifact_payload is not None
    assert resp.skill_used == "duty_cycle.md"


def test_malformed_llm_retries_then_falls_back(fake_retrieve, fake_llm):
    client = fake_llm({"garbage": "not a valid response"})
    plan = pl.plan_query("What is the MIG duty cycle at 200 A on 240 VAC?")
    ev = ra.gather_evidence(plan, document_id="doc-1")
    resp = rp.respond(plan, ev)

    # One initial call + one repair retry
    assert len(client.calls) == 2
    assert resp.skill_used == "fallback"
    assert resp.confidence_band == "low"


def test_null_llm_returns_fallback(fake_retrieve, fake_llm):
    fake_llm(lambda *a, **k: None)
    plan = pl.plan_query("What polarity for flux-cored welding?")
    ev = ra.gather_evidence(plan, document_id="doc-1")
    resp = rp.respond(plan, ev)
    assert resp.skill_used == "fallback"
    assert resp.citations  # falls back with retrieved citations


def test_fallback_response_carries_evidence_citations(fake_retrieve, fake_llm):
    fake_llm(None)
    plan = pl.plan_query("What is the MIG duty cycle at 200 A?")
    ev = ra.gather_evidence(plan, document_id="doc-1")
    resp = rp.respond(plan, ev)
    assert len(resp.citations) >= 1
    # Citations come from evidence chunks
    pages = {c.page for c in resp.citations}
    assert 7 in pages


def test_missing_answer_text_is_malformed(fake_retrieve, fake_llm):
    fake_llm({"citations": [], "confidence_band": "high"})
    plan = pl.plan_query("What is the MIG duty cycle at 200 A?")
    ev = ra.gather_evidence(plan, document_id="doc-1")
    resp = rp.respond(plan, ev)
    assert resp.skill_used == "fallback"


def test_empty_answer_text_is_malformed(fake_retrieve, fake_llm):
    fake_llm({"answer_text": "   ", "citations": [], "confidence_band": "high"})
    plan = pl.plan_query("What is the MIG duty cycle at 200 A?")
    ev = ra.gather_evidence(plan, document_id="doc-1")
    resp = rp.respond(plan, ev)
    assert resp.skill_used == "fallback"


def test_citations_with_non_integer_page_dropped(fake_retrieve, fake_llm):
    fake_llm({
        "answer_text": "x",
        "citations": [
            {"page": "not-a-page", "section": "s"},   # dropped
            {"page": 7, "section": "Specs"},          # kept
        ],
        "confidence_band": "medium",
    })
    plan = pl.plan_query("What is the MIG duty cycle at 200 A?")
    ev = ra.gather_evidence(plan, document_id="doc-1")
    resp = rp.respond(plan, ev)
    assert len(resp.citations) == 1
    assert resp.citations[0].page == 7


def test_invalid_confidence_band_coerced_to_medium(fake_retrieve, fake_llm):
    fake_llm({
        "answer_text": "x",
        "citations": [{"page": 7, "section": "s"}],
        "confidence_band": "SOMEWHAT",
    })
    plan = pl.plan_query("What is the MIG duty cycle at 200 A?")
    ev = ra.gather_evidence(plan, document_id="doc-1")
    resp = rp.respond(plan, ev)
    assert resp.confidence_band == "medium"


def test_tool_use_input_schema_required_fields():
    """Smoke-check that the RESPONDER_TOOL schema declares required fields."""
    assert rp.RESPONDER_TOOL["name"] == "submit_response"
    required = rp.RESPONDER_TOOL["input_schema"]["required"]
    assert "answer_text" in required
    assert "citations" in required
    assert "confidence_band" in required


def test_render_evidence_block_includes_data_hits_and_chunks(fake_retrieve):
    plan = pl.plan_query("What is the MIG duty cycle at 200 A on 240 VAC?")
    ev = ra.gather_evidence(plan, document_id="doc-1")
    block = rp.render_evidence_block(ev, plan.raw_question)
    assert "DATA_HITS" in block or "CHUNKS" in block
    assert "QUESTION:" in block


def test_render_evidence_block_tool_errors_surface():
    from app.schemas.agent import Evidence
    ev = Evidence(tool_errors=[{"tool": "x", "status": "miss", "code": "z", "message": "m"}])
    block = rp.render_evidence_block(ev, "q")
    assert "TOOL_ERRORS" in block
    assert "x" in block
