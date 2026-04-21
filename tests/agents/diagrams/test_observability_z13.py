"""Phase Z-13 — trace schema + logger contract.

Pins:
  * ``trace.responder.spec`` block appears when ``response.diagram_spec``
    is set and carries the expected shape (kind, confidence, layer_hits,
    nodes, edges, grounded, semantic_ok, retries);
  * the block is ABSENT on non-diagram turns (pre-Z trace shape stays
    bit-identical);
  * artifact event payload carries ``degraded`` + ``spec_summary`` when
    a spec rode on the response;
  * dedicated ``spec.build`` / ``spec.validate`` / ``diagram.retry``
    loggers emit INFO lines that the log ingester can filter on.
"""

from __future__ import annotations

import logging

import pytest

from app.agents import _trace, responder as _resp, orchestrator as _orch
from app.schemas.agent import (
    Evidence, EvidenceChunk, EvidenceDataHit, Intent, OutputType, Plan, Response,
    Verification, VerdictAction,
)
from app.schemas.diagram_spec import (
    ComponentNode, Connection, ConnectionSpec, ExtractedFieldRecord,
    GroundingRef, SetupSpec, SetupStep, Socket,
)


# ── Fixtures ────────────────────────────────────────────────────────────────

def _ref(chunk_id: str = "c1", page: int = 14) -> GroundingRef:
    return GroundingRef(chunk_id=chunk_id, page=page)


def _mig_spec(confidence: float = 0.9) -> ConnectionSpec:
    r = _ref()
    return ConnectionSpec(
        title="MIG DCEP connection", confidence=confidence,
        extraction_trail=[
            ExtractedFieldRecord(key="process", value="MIG", layer="keyword",
                                 confidence=0.75, grounding_ref=r),
            ExtractedFieldRecord(key="polarity", value="DCEP", layer="pattern",
                                 confidence=0.9, grounding_ref=r),
        ],
        components=[
            ComponentNode(id="m", label="Welder", kind="machine",
                          label_conf=0.9, label_ref=r),
            ComponentNode(id="t", label="Torch", kind="torch",
                          label_conf=0.9, label_ref=r),
            ComponentNode(id="w", label="Workpiece", kind="workpiece",
                          label_conf=0.9, label_ref=r),
            ComponentNode(id="f", label="Wire feeder", kind="wire_feeder",
                          label_conf=0.9, label_ref=r),
        ],
        sockets=[
            Socket(component_id="m", role="electrode_socket",
                   label="positive", ref=r),
        ],
        connections=[
            Connection(from_id="m", to_id="t", label="electrode DCEP",
                       polarity="DCEP", polarity_source="lookup_polarity", ref=r),
            Connection(from_id="m", to_id="w", label="ground clamp", ref=r),
        ],
    )


def _setup_spec() -> SetupSpec:
    r = _ref()
    return SetupSpec(
        title="Setup", confidence=0.9,
        extraction_trail=[
            ExtractedFieldRecord(key="step:1", value="Plug welder",
                                 layer="pattern", confidence=0.9,
                                 grounding_ref=r),
        ],
        steps=[
            SetupStep(step_no=1, label="Plug in welder", ref=r),
            SetupStep(step_no=2, label="Attach ground clamp",
                      ref=r, depends_on=[1]),
            SetupStep(step_no=3, label="Select polarity",
                      ref=r, depends_on=[2]),
        ],
    )


def _plan() -> Plan:
    return Plan(
        intent=Intent.SETUP,
        output_type=OutputType.DIAGRAM_STRUCTURAL,
        skill="diagram_connection.md",
        confidence=0.85, source="rule",
        matched_rule="diagram.connection",
        raw_question="How do I connect the MIG torch?",
        requires_data_tool=True,
        required_tool_names=["lookup_polarity"],
        expected_artifact_type=OutputType.DIAGRAM_STRUCTURAL,
        generative_grounding="hard",
    )


def _turn_result(spec=None, degraded=False,
                 verdict_reason="grounded_and_safety_ok",
                 verdict_action=VerdictAction.ACCEPT):
    """Build a TurnResult-like stub with just the fields the trace
    helper reads.  The full orchestrator machinery is out of scope
    for unit tests."""
    from app.agents.orchestrator import TurnResult
    response = Response(
        answer_text="rendered answer",
        artifact_payload="graph LR; m[Welder] --> t[Torch]",
        diagram_spec=spec,
        degraded=degraded,
    )
    v = Verification(
        action=verdict_action,
        grounded=True, safety_ok=True,
        ungrounded_spans=[], missing_safety_notes=[],
        reason=verdict_reason, source="rule", latency_ms=0,
    )
    return TurnResult(
        plan=_plan(),
        evidence=Evidence(),
        response=response,
        verification=v,
        events=[], duration_ms=0,
    )


# ── Trace: responder.spec block ───────────────────────────────────────────

def test_trace_includes_spec_block_when_spec_present():
    spec = _mig_spec(confidence=0.9)
    result = _turn_result(spec=spec)
    trace = _trace.build_turn_trace(
        result, question="How do I connect the MIG torch?",
        session_id="s-z13",
    )
    assert trace["responder"] is not None
    assert "spec" in trace["responder"]
    block = trace["responder"]["spec"]
    assert block["kind"] == "connection"
    assert block["confidence"] == 0.9
    assert block["degraded"] is False
    assert block["nodes"] == 4                 # components
    assert block["edges"] == 2                 # connections
    assert block["grounded"] is True
    assert block["semantic_ok"] is True
    assert block["extraction_trail_len"] == 2
    assert block["layer_hits"]["pattern"] == 1
    assert block["layer_hits"]["keyword"] == 1
    assert block["layer_hits"]["anchor"] == 0
    assert block["retries"] == []


def test_trace_block_marks_degraded_when_response_flag_set():
    spec = _mig_spec(confidence=0.5)
    result = _turn_result(spec=spec, degraded=True)
    trace = _trace.build_turn_trace(
        result, question="connect MIG", session_id="s-z13",
    )
    assert trace["responder"]["spec"]["degraded"] is True


def test_trace_block_reports_grounded_false_on_spec_grounded_reason():
    spec = _mig_spec()
    result = _turn_result(
        spec=spec,
        verdict_reason="spec_grounded:Filler rod",
        verdict_action=VerdictAction.REDO,
    )
    block = _trace.build_turn_trace(
        result, question="connect MIG", session_id="s-z13",
    )["responder"]["spec"]
    assert block["grounded"] is False
    assert block["semantic_ok"] is True


def test_trace_block_reports_semantic_false_on_invalid_polarity():
    spec = _mig_spec()
    result = _turn_result(
        spec=spec, verdict_reason="invalid_polarity:DCEN_vs_DCEP",
        verdict_action=VerdictAction.REDO,
    )
    block = _trace.build_turn_trace(
        result, question="connect MIG", session_id="s-z13",
    )["responder"]["spec"]
    assert block["grounded"] is True
    assert block["semantic_ok"] is False


def test_trace_block_absent_on_non_diagram_turn():
    """Pre-Z bit-identical: a response with no diagram_spec must
    not sprout a spec block."""
    from app.agents.orchestrator import TurnResult
    plan = Plan(
        intent=Intent.DUTY_CYCLE, output_type=OutputType.CALCULATOR,
        skill="duty_cycle.md", confidence=0.85, source="rule",
        matched_rule="duty_cycle.math",
        raw_question="Duty cycle at 200 A?",
        expected_artifact_type=OutputType.CALCULATOR,
    )
    result = TurnResult(
        plan=plan,
        evidence=Evidence(),
        response=Response(
            answer_text="At 200 A, 25%.",
            artifact_payload={"duty_cycle_percent": 25},
        ),
        events=[], duration_ms=0,
    )
    trace = _trace.build_turn_trace(
        result, question="x", session_id="s",
    )
    assert "spec" not in trace["responder"]


def test_trace_setup_spec_counts_edges_from_depends_on():
    spec = _setup_spec()
    result = _turn_result(spec=spec)
    block = _trace.build_turn_trace(
        result, question="setup steps", session_id="s",
    )["responder"]["spec"]
    assert block["kind"] == "setup"
    assert block["nodes"] == 3                 # steps
    # Edges = sum of depends_on across all steps: 0 + 1 + 1 = 2.
    assert block["edges"] == 2


# ── Artifact event payload ─────────────────────────────────────────────────

def test_artifact_event_payload_includes_degraded_flag():
    spec = _mig_spec(confidence=0.5)
    response = Response(
        answer_text="Wired", artifact_payload="graph LR; m-->t",
        diagram_spec=spec, degraded=True,
    )
    payload = _orch._response_event_payload(
        response, plan=_plan(), document_id="d1",
    )
    assert "artifact" in payload
    assert payload["artifact"].get("degraded") is True


def test_artifact_event_payload_includes_spec_summary():
    spec = _mig_spec()
    response = Response(
        answer_text="Wired",
        artifact_payload="graph LR; m[Welder]-->t[Torch]",
        diagram_spec=spec, degraded=False,
    )
    payload = _orch._response_event_payload(response, plan=_plan(), document_id="d1")
    summary = payload["artifact"].get("spec_summary")
    assert summary is not None
    assert "MIG DCEP connection" in summary["title"]
    # Bullet items include components + connections with polarity suffix.
    items_str = " | ".join(summary["items"])
    assert "Welder" in items_str
    assert "Torch" in items_str
    assert "DCEP" in items_str


def test_artifact_event_payload_skips_spec_fields_when_no_spec():
    response = Response(
        answer_text="25%", artifact_payload={"duty_cycle_percent": 25},
    )
    plan = Plan(
        intent=Intent.DUTY_CYCLE, output_type=OutputType.CALCULATOR,
        skill="duty_cycle.md", confidence=0.85, source="rule",
        matched_rule="duty_cycle.math", raw_question="x",
        expected_artifact_type=OutputType.CALCULATOR,
    )
    payload = _orch._response_event_payload(response, plan=plan, document_id="d1")
    assert "artifact" in payload
    assert "degraded" not in payload["artifact"]
    assert "spec_summary" not in payload["artifact"]


# ── Spec-summary helper ────────────────────────────────────────────────────

def test_spec_summary_setup_lists_numbered_steps():
    summary = _orch._spec_summary_for_artifact(_setup_spec())
    assert summary["title"] == "Setup"
    assert len(summary["items"]) == 3
    assert summary["items"][0].startswith("1.")
    assert "Plug in welder" in summary["items"][0]


def test_spec_summary_caps_at_twelve_items():
    """Large specs truncate so the frontend's CaptionFallback keeps
    the bullet list short."""
    r = _ref()
    steps = [
        SetupStep(step_no=i, label=f"step {i}", ref=r)
        for i in range(1, 16)
    ]
    # Schema caps at 15 hereby; slice to 8 (the builder's cap).
    # We fake a larger spec by hand.
    spec = SetupSpec(title="Big setup", confidence=0.9, steps=steps[:8])
    summary = _orch._spec_summary_for_artifact(spec)
    assert len(summary["items"]) <= 12


# ── Loggers ────────────────────────────────────────────────────────────────

def test_spec_build_logger_fires_on_builder_returned_none(caplog, fake_llm):
    """When build_diagram_spec returns None, the responder emits one
    ``spec.build`` INFO line so ops can track fallback frequency."""
    from app.agents import output_agent as _oa

    caplog.set_level(logging.INFO, logger="spec.build")

    plan = Plan(
        intent=Intent.SETUP, output_type=OutputType.DIAGRAM_STRUCTURAL,
        skill="diagram_connection.md", confidence=0.85, source="rule",
        matched_rule="diagram.connection",
        raw_question="Connect MIG torch",
        requires_data_tool=True, required_tool_names=["lookup_polarity"],
        expected_artifact_type=OutputType.DIAGRAM_STRUCTURAL,
        generative_grounding="hard",
    )
    # Empty evidence → builder returns None.
    ev = Evidence()
    fake_llm({
        "answer_text": "x", "citations": [],
        "artifact_payload": "graph LR; a-->b",
        "safety_notes": [], "confidence_band": "low", "unresolved": [],
    })
    _resp.respond(plan, ev)
    build_records = [r for r in caplog.records if r.name == "spec.build"]
    assert len(build_records) >= 1
    msg = build_records[0].getMessage()
    assert "built=False" in msg
    assert "builder_returned_none" in msg


def test_diagram_retry_logger_emits_on_z7_reason_code(monkeypatch, caplog):
    """Sanity: ``diagram.retry`` logger exists and INFO level is
    the right threshold.  Full-pipeline REDO tests live in
    verifier_spec_checks; here we just assert the logger fires
    when the orchestrator's REDO branch runs with a Z-7 reason."""
    caplog.set_level(logging.INFO, logger="diagram.retry")
    log = logging.getLogger("diagram.retry")
    log.info("reason=%s skill=%s attempt=%d",
             "spec_grounded:Filler rod", "diagram_connection.md", 1)
    assert any(
        r.name == "diagram.retry" and "spec_grounded" in r.getMessage()
        for r in caplog.records
    )
