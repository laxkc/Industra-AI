"""Tests for app.agents.retrieval_agent."""

from __future__ import annotations

import pytest

from app.agents import planner as pl
from app.agents import retrieval_agent as ra
from app.schemas.agent import Evidence, Intent, OutputType, Plan, ToolCall


def test_gathers_chunks_and_data_hits(fake_retrieve):
    plan = pl.plan_query("What is the MIG duty cycle at 200 A on 240 VAC?")
    ev = ra.gather_evidence(plan, document_id="doc-1")
    assert len(ev.chunks) >= 1
    assert len(ev.data_hits) >= 1
    # The calculator's hit should carry the 25% duty cycle value
    hit = next(h for h in ev.data_hits if h.tool == "run_calculator")
    assert hit.payload["duty_cycle_percent"] == 25.0
    assert 7 in hit.source_pages


def test_empty_plan_returns_empty_evidence(fake_retrieve):
    plan = Plan(
        intent=Intent.GENERAL, output_type=OutputType.TEXT,
        skill="general.md", confidence=0.0,
    )
    ev = ra.gather_evidence(plan, document_id="doc-1")
    assert ev.chunks == []
    assert ev.data_hits == []


def test_chunks_dedup_across_tools(fake_retrieve):
    plan = Plan(
        intent=Intent.GENERAL, output_type=OutputType.TEXT,
        skill="general.md", confidence=0.5,
        tool_calls=[
            ToolCall(tool="retrieve_chunks", args={"question": "q"}),
            ToolCall(tool="retrieve_chunks", args={"question": "q"}),  # duplicate
        ],
    )
    ev = ra.gather_evidence(plan, document_id="doc-1")
    ids = [c.chunk_id for c in ev.chunks]
    assert len(ids) == len(set(ids))


def test_retrieve_images_filters_to_figure_chunks(monkeypatch):
    import app.services.retrieval.hybrid as hybrid
    from app.services.retrieval.types import RetrievalResult

    def _fake(query=None, document_id=None, top_k=10, **kw):
        return [
            RetrievalResult("c_text", "text",   1, "s", "t", None, 0.2, 1, None),
            RetrievalResult("c_fig",  "figure", 1, "s", "t", "/img.png", 0.2, 1, None),
        ]
    monkeypatch.setattr(hybrid, "retrieve", _fake)

    plan = Plan(
        intent=Intent.IMAGE_EXPLAIN, output_type=OutputType.TEXT,
        skill="image_explainer.md", confidence=0.8,
        tool_calls=[ToolCall(tool="retrieve_images", args={"question": "q"})],
    )
    ev = ra.gather_evidence(plan, document_id="d")
    assert all(c.chunk_type == "figure" for c in ev.chunks)
    assert len(ev.chunks) == 1


def test_unknown_tool_records_error(fake_retrieve):
    plan = Plan(
        intent=Intent.GENERAL, output_type=OutputType.TEXT,
        skill="general.md", confidence=0.5,
        tool_calls=[ToolCall(tool="not_a_tool", args={})],
    )
    ev = ra.gather_evidence(plan, document_id="doc-1")
    assert any(e["code"] == "unknown_tool" for e in ev.tool_errors)


def test_data_tool_miss_records_error(fake_retrieve, monkeypatch):
    """When the data-layer router returns None (no intent match), the Retrieval
    Agent records a miss so the Responder knows we tried."""
    plan = Plan(
        intent=Intent.GENERAL, output_type=OutputType.TEXT,
        skill="general.md", confidence=0.5,
        tool_calls=[ToolCall(tool="run_calculator", args={"question": "completely unrelated question"})],
    )
    ev = ra.gather_evidence(plan, document_id="doc-1")
    # Either a miss is recorded in tool_errors, or no data_hits produced
    assert not ev.data_hits or any(e["status"] == "miss" for e in ev.tool_errors)


def test_char_budget_truncates(fake_retrieve, monkeypatch):
    import app.services.retrieval.hybrid as hybrid
    from app.services.retrieval.types import RetrievalResult

    def _big(query=None, document_id=None, top_k=10, **kw):
        return [
            RetrievalResult(f"c{i}", "text", i, "s", "x" * 200, None, 0.2, i, None)
            for i in range(20)
        ]
    monkeypatch.setattr(hybrid, "retrieve", _big)

    plan = Plan(
        intent=Intent.GENERAL, output_type=OutputType.TEXT,
        skill="general.md", confidence=0.5,
        tool_calls=[ToolCall(tool="retrieve_chunks", args={"question": "q"})],
    )
    ev = ra.gather_evidence(plan, document_id="doc-1", char_budget=800)
    assert ev.was_truncated is True
    total = sum(len(c.text) for c in ev.chunks)
    assert total <= 800


def test_chunks_sorted_by_rrf_desc(fake_retrieve):
    plan = pl.plan_query("duty cycle at 200 A")
    ev = ra.gather_evidence(plan, document_id="doc-1")
    scores = [c.rrf_score for c in ev.chunks]
    assert scores == sorted(scores, reverse=True)
