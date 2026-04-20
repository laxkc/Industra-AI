"""Phase V-5 — Reasoner unit tests.

Covers the public surface of :mod:`app.agents.reasoner`:

* the LLM round-trip wraps the canonical ``reasoning.md`` skill,
* the trace dataclass renders into a hint and a dict,
* every failure mode (LLM error, malformed output, missing skill,
  thin evidence) returns an empty trace so the orchestrator can
  continue without a thinking step.
"""

from __future__ import annotations

import pytest

from app.agents import reasoner as rz
from app.schemas.agent import (
    Evidence,
    EvidenceChunk,
    EvidenceDataHit,
    Intent,
    OutputType,
    Plan,
)


# ── Helpers ─────────────────────────────────────────────────────────────────

def _chunks(n: int = 3) -> list[EvidenceChunk]:
    return [
        EvidenceChunk(
            chunk_id=f"c{i}", chunk_type="text", page_number=10 + i,
            section_heading="Specs", text=f"chunk {i} body", rrf_score=0.2,
        )
        for i in range(n)
    ]


def _plan(*, requires_reasoning: bool = True,
          required_tool_names: list[str] | None = None,
          expected: OutputType | None = OutputType.TABLE) -> Plan:
    return Plan(
        intent=Intent.SPECS,
        output_type=expected or OutputType.TEXT,
        skill="specs.md",
        confidence=0.85,
        requires_reasoning=requires_reasoning,
        required_tool_names=list(required_tool_names or []),
        expected_artifact_type=expected,
        raw_question="Compare MIG vs TIG duty cycle.",
    )


# ── ReasoningTrace shape ────────────────────────────────────────────────────

def test_empty_trace_is_empty():
    t = rz.ReasoningTrace()
    assert t.is_empty is True
    assert t.to_hint() == ""


def test_trace_with_summary_only_renders_hint():
    t = rz.ReasoningTrace(summary="emphasise duty cycle")
    assert t.is_empty is False
    hint = t.to_hint()
    assert hint.startswith("REASONING:")
    assert "duty cycle" in hint
    assert "KEY_POINTS" not in hint


def test_trace_renders_key_points_under_header():
    t = rz.ReasoningTrace(
        summary="compare amps and voltage",
        key_points=["amperage range", "input voltage"],
    )
    hint = t.to_hint()
    assert "KEY_POINTS:" in hint
    assert "- amperage range" in hint
    assert "- input voltage" in hint


def test_trace_to_dict_serialises_all_fields():
    # Phase W-4 added ``skipped_reason``; W-10 added ``scaffold`` +
    # ``scaffold_schema``; Y-9 added ``tool_calls_count``.  Default-
    # shape traces have all the optional fields at their safe zero.
    t = rz.ReasoningTrace(summary="x", key_points=["a"], source="llm", elapsed_ms=42)
    d = t.to_dict()
    assert d == {
        "summary": "x",
        "key_points": ["a"],
        "source": "llm",
        "elapsed_ms": 42,
        "skipped_reason": None,
        "scaffold": None,
        "scaffold_schema": "default",
        "tool_calls_count": 0,
    }


def test_trace_to_dict_serialises_skipped_reason():
    """Phase W-4: skip paths preserve the reason through to_dict."""
    t = rz.ReasoningTrace(source="rule", skipped_reason="thin_evidence")
    assert t.to_dict()["skipped_reason"] == "thin_evidence"


# ── reason() — happy path ───────────────────────────────────────────────────

def test_reason_returns_llm_trace_when_tool_call_succeeds(fake_llm):
    fake_llm({"summary": "MIG has higher duty cycle than TIG.",
              "key_points": ["duty cycle %", "amperage range"]})
    plan = _plan()
    evidence = Evidence(chunks=_chunks(), data_hits=[])

    trace = rz.reason(plan, evidence, question="MIG vs TIG?")

    assert trace.source == "llm"
    assert trace.summary == "MIG has higher duty cycle than TIG."
    assert trace.key_points == ["duty cycle %", "amperage range"]
    assert trace.is_empty is False


def test_reason_prompt_includes_intent_expected_artifact_and_required_tools(fake_llm):
    """The prompt the reasoner sends must surface the contract bits the
    skill body relies on so the LLM can pick the right attributes."""
    captured = {}

    def _record(system, user, tool, **kw):
        captured["system"] = system
        captured["user"] = user
        captured["tool"] = tool
        return {"summary": "ok", "key_points": []}

    fake_llm(_record)
    plan = _plan(required_tool_names=["run_calculator"])
    evidence = Evidence(
        chunks=_chunks(),
        data_hits=[EvidenceDataHit(
            tool="run_calculator", payload={"duty_cycle_percent": 25},
            source_pages=[7], source_sections=["Specs"],
        )],
    )

    rz.reason(plan, evidence, question="duty cycle?")

    user = captured["user"]
    assert "INTENT: specs" in user
    assert "EXPECTED_ARTIFACT: table" in user
    assert "REQUIRED_TOOLS: run_calculator" in user
    assert "DATA_HITS:" in user
    assert "duty_cycle_percent=25" in user
    assert "QUESTION: duty cycle?" in user


# ── reason() — degradation paths ────────────────────────────────────────────

def test_reason_returns_empty_trace_when_evidence_is_thin(fake_llm):
    """Skill instructions: don't invent on thin evidence — yield to
    the orchestrator's clarify path."""
    called = {"n": 0}

    def _bump(*a, **kw):
        called["n"] += 1
        return {"summary": "should not run", "key_points": []}

    fake_llm(_bump)
    plan = _plan()
    evidence = Evidence(chunks=[], data_hits=[])  # thin

    trace = rz.reason(plan, evidence)

    assert trace.is_empty is True
    assert called["n"] == 0  # LLM was never invoked
    # Phase W-4: thin-evidence skip carries a specific reason.
    assert trace.skipped_reason == "thin_evidence"


def test_reason_returns_fallback_trace_when_llm_returns_none(fake_llm):
    fake_llm(None)  # client returns None — simulates API/refusal failure
    plan = _plan()
    evidence = Evidence(chunks=_chunks(), data_hits=[])

    trace = rz.reason(plan, evidence)

    assert trace.is_empty is True
    assert trace.source == "rule"
    # Phase W-4: LLM-refusal skip carries a distinct reason from
    # the thin-evidence / skill-missing skips.
    assert trace.skipped_reason == "llm_no_tool_use"


def test_reason_drops_non_string_key_points(fake_llm):
    """Defensive parse — if the LLM violates the schema and returns a
    mixed list, only string entries survive."""
    fake_llm({"summary": "x", "key_points": ["good", 42, "", "  "]})
    plan = _plan()
    evidence = Evidence(chunks=_chunks(), data_hits=[])

    trace = rz.reason(plan, evidence)

    assert trace.key_points == ["good"]


def test_reason_returns_empty_trace_when_skill_missing(monkeypatch, fake_llm):
    """If reasoning.md isn't loaded, the reasoner short-circuits — no
    LLM round-trip, no exception."""
    from app.agents import _skills
    monkeypatch.setattr(_skills, "get_skill", lambda name: None)
    fake_llm({"summary": "should not be called", "key_points": []})

    plan = _plan()
    evidence = Evidence(chunks=_chunks(), data_hits=[])

    trace = rz.reason(plan, evidence)

    assert trace.is_empty is True
    # Phase W-4: skill-missing carries its own reason so ops can
    # tell it apart from thin-evidence / LLM-error skips.
    assert trace.skipped_reason == "skill_missing"
