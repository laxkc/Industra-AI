"""Phase V-3 regression — the verifier enforces two new invariants
from the plan's execution contract:

- ``shape_ok`` — ``response.artifact_payload`` matches
  ``plan.expected_artifact_type`` (shape inference via the single
  canonical ``artifact_normalise.shape_for_output_type``).
- ``tool_ok`` — every ``plan.required_tool_names[]`` entry produced a
  matching ``Evidence.data_hits[]`` entry.

Both checks default to True when the plan doesn't declare them, so
turns without a Phase-V contract (fallback / safety / image-explain)
remain untouched.
"""

from __future__ import annotations

import pytest

from app.agents import verifier_agent as ver
from app.schemas.agent import (
    Citation,
    Evidence,
    EvidenceChunk,
    EvidenceDataHit,
    Intent,
    OutputType,
    Plan,
    Response,
    VerdictAction,
)


# ── Helpers ─────────────────────────────────────────────────────────────────

def _chunks(n: int = 3) -> list[EvidenceChunk]:
    return [
        EvidenceChunk(
            chunk_id=f"c{i}", chunk_type="text", page_number=10 + i,
            section_heading="S", text=f"chunk {i}", rrf_score=0.2,
        )
        for i in range(n)
    ]


def _mk_response(answer: str = "ok", artifact=None) -> Response:
    return Response(
        answer_text=answer,
        citations=[Citation(page=7, section="Specs")],
        artifact_payload=artifact,
        safety_notes=[], confidence_band="high", unresolved=[],
        skill_used="specs.md",
    )


def _mk_plan(*,
             expected: OutputType | None = None,
             requires_data_tool: bool = False,
             required_tool_names: list[str] | None = None) -> Plan:
    return Plan(
        intent=Intent.SPECS,
        output_type=expected or OutputType.TEXT,
        skill="specs.md",
        confidence=0.85,
        tool_calls=[],
        expected_artifact_type=expected,
        requires_data_tool=requires_data_tool,
        required_tool_names=list(required_tool_names or []),
    )


# ── Shape check ────────────────────────────────────────────────────────────

def test_shape_check_skipped_when_expected_is_none():
    plan = _mk_plan(expected=None)
    response = _mk_response(artifact=None)
    ok, reason = ver._artifact_shape_check(response, plan)
    assert ok is True
    assert reason == ""


def test_shape_check_rejects_missing_artifact_when_expected_is_table():
    plan = _mk_plan(expected=OutputType.TABLE)
    response = _mk_response(artifact=None)
    ok, reason = ver._artifact_shape_check(response, plan)
    assert ok is False
    assert reason == "artifact_missing:table"


def test_shape_check_rejects_dict_on_flowchart_turn():
    """Flowchart expects a string; a dict payload fails."""
    plan = _mk_plan(expected=OutputType.FLOWCHART)
    response = _mk_response(artifact={"mermaid": "flowchart TD; A-->B"})
    ok, reason = ver._artifact_shape_check(response, plan)
    assert ok is False
    assert reason == "artifact_shape_mismatch:flowchart"


def test_shape_check_accepts_string_on_flowchart_turn():
    plan = _mk_plan(expected=OutputType.FLOWCHART)
    response = _mk_response(artifact="flowchart TD; A-->B")
    ok, reason = ver._artifact_shape_check(response, plan)
    assert ok is True
    assert reason == ""


def test_shape_check_accepts_dict_on_table_turn():
    plan = _mk_plan(expected=OutputType.TABLE)
    response = _mk_response(artifact={
        "columns": ["A", "B"], "rows": [["1", "2"]],
    })
    ok, reason = ver._artifact_shape_check(response, plan)
    assert ok is True


def test_shape_check_rejects_string_on_calculator_turn():
    plan = _mk_plan(expected=OutputType.CALCULATOR)
    response = _mk_response(artifact="this should be a dict")
    ok, reason = ver._artifact_shape_check(response, plan)
    assert ok is False
    assert reason == "artifact_shape_mismatch:calculator"


# ── Tool-invocation check ──────────────────────────────────────────────────

def test_tool_check_skipped_when_not_required():
    plan = _mk_plan(requires_data_tool=False)
    evidence = Evidence(chunks=_chunks(), data_hits=[])
    ok, reason = ver._tool_invocation_check(plan, evidence)
    assert ok is True


def test_tool_check_fails_when_required_tool_missing():
    plan = _mk_plan(
        requires_data_tool=True,
        required_tool_names=["run_calculator"],
    )
    evidence = Evidence(chunks=_chunks(), data_hits=[])
    ok, reason = ver._tool_invocation_check(plan, evidence)
    assert ok is False
    assert reason == "tool_not_invoked:run_calculator"


def test_tool_check_passes_when_required_tool_produced_data_hit():
    plan = _mk_plan(
        requires_data_tool=True,
        required_tool_names=["run_calculator"],
    )
    evidence = Evidence(
        chunks=_chunks(),
        data_hits=[EvidenceDataHit(
            tool="run_calculator",
            payload={"duty_cycle_percent": 25},
            source_pages=[7], source_sections=["Specs"],
        )],
    )
    ok, reason = ver._tool_invocation_check(plan, evidence)
    assert ok is True


def test_tool_check_reports_deterministic_missing_tool_on_multi_required():
    """When multiple tools are required and more than one is missing,
    report the alphabetically-first so the tag is deterministic
    across retries."""
    plan = _mk_plan(
        requires_data_tool=True,
        required_tool_names=["run_calculator", "lookup_polarity"],
    )
    evidence = Evidence(chunks=_chunks(), data_hits=[])
    ok, reason = ver._tool_invocation_check(plan, evidence)
    assert ok is False
    assert reason == "tool_not_invoked:lookup_polarity"


# ── End-to-end: verify() wires them into the verdict ───────────────────────

def test_verify_flips_verdict_to_redo_on_shape_mismatch():
    plan = _mk_plan(expected=OutputType.TABLE)
    response = _mk_response(answer="ok", artifact="should be a dict")
    evidence = Evidence(chunks=_chunks(), data_hits=[])
    v = ver.verify(response, evidence, plan, redo_attempt=0, max_redos=1)
    assert v.action == VerdictAction.REDO
    assert v.reason.startswith("artifact_shape_mismatch")
    assert v.shape_ok is False


def test_verify_flips_verdict_to_redo_on_missing_tool():
    plan = _mk_plan(
        expected=OutputType.CALCULATOR,
        requires_data_tool=True,
        required_tool_names=["run_calculator"],
    )
    response = _mk_response(answer="ok", artifact={"duty_cycle_percent": 25})
    evidence = Evidence(chunks=_chunks(), data_hits=[])
    v = ver.verify(response, evidence, plan, redo_attempt=0, max_redos=1)
    # Shape is OK (dict for calculator), but the tool wasn't invoked.
    assert v.shape_ok is True
    assert v.tool_ok is False
    assert v.action == VerdictAction.REDO
    assert v.reason.startswith("tool_not_invoked")


def test_verify_accepts_after_max_redos_on_shape_failure():
    """Phase V retry bound — shape / tool mismatches share the same
    ``VERIFIER_MAX_REDOS`` cap as the existing ungrounded-spans path.
    No indefinite looping."""
    plan = _mk_plan(expected=OutputType.TABLE)
    response = _mk_response(answer="ok", artifact="string not dict")
    evidence = Evidence(chunks=_chunks(), data_hits=[])
    v = ver.verify(response, evidence, plan, redo_attempt=1, max_redos=1)
    assert v.action == VerdictAction.ACCEPT
    assert "after_max_redos" in v.reason


def test_verify_safety_still_trumps_shape_and_tool():
    """Precedence — BLOCK (safety) always wins, even when shape and
    tool also fail."""
    plan = _mk_plan(
        expected=OutputType.TABLE,
        requires_data_tool=True,
        required_tool_names=["run_calculator"],
    )
    plan.intent = Intent.SAFETY  # engages _safety_check
    response = Response(
        answer_text="paraphrased safety",
        citations=[],
        artifact_payload="wrong shape",
        safety_notes=[],
        confidence_band="low",
        unresolved=[],
        skill_used="safety.md",
    )
    evidence = Evidence(
        chunks=_chunks(),
        data_hits=[EvidenceDataHit(
            tool="lookup_safety",
            payload={"text_verbatim": "WARNING: electric shock"},
            source_pages=[3], source_sections=["Fume"],
        )],
    )
    v = ver.verify(response, evidence, plan, redo_attempt=0, max_redos=1)
    assert v.action == VerdictAction.BLOCK


def test_verify_redo_hint_mentions_artifact_shape():
    plan = _mk_plan(expected=OutputType.FLOWCHART)
    response = _mk_response(artifact={"mermaid": "flowchart TD; A-->B"})
    evidence = Evidence(chunks=_chunks(), data_hits=[])
    v = ver.verify(response, evidence, plan, redo_attempt=0, max_redos=1)
    hint = ver.build_redo_hint(v)
    assert "OutputType" in hint
    assert "flowchart" in hint


def test_verify_redo_hint_mentions_missing_tool():
    plan = _mk_plan(
        expected=OutputType.CALCULATOR,
        requires_data_tool=True,
        required_tool_names=["run_calculator"],
    )
    response = _mk_response(artifact={"duty_cycle_percent": 25})
    evidence = Evidence(chunks=_chunks(), data_hits=[])
    v = ver.verify(response, evidence, plan, redo_attempt=0, max_redos=1)
    hint = ver.build_redo_hint(v)
    assert "run_calculator" in hint
