"""Phase Y-11 — memory observability tests.

Pins two classes of signals:
  * ``turn.trace.memory.followup`` mirrors the classification the
    planner saw — so an ops analyst can correlate ``plan.source``
    with the specific cues that fired.
  * ``memory.op`` logger emits exactly one INFO line per read /
    write, with the canonical field set (session / namespace /
    bytes / elapsed_ms).

These tests run under the observability project's default node
environment — no DB, no Anthropic client.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import pytest


# ── Logger hook ────────────────────────────────────────────────────────────

@pytest.fixture
def memory_op_logs(caplog):
    caplog.set_level(logging.INFO, logger="memory.op")
    return caplog


# ── Trace: followup block ──────────────────────────────────────────────────

def test_trace_memory_block_carries_followup_classification(tmp_path):
    """The trace's ``memory.followup`` echoes what the planner saw
    — same function (``detect_followup``) called with the same
    inputs, so confidence + signals + inherited_parameters match."""
    from app.agents import _memory, _trace
    from app.agents._memory import NamespaceEntry
    from app.agents._followup import detect_followup
    from app.schemas.agent import Intent, OutputType, Plan, Evidence

    # Build a snapshot with recent session_state so the detector fires.
    snap = _memory.MemorySnapshot(
        session_id="s-tr-11",
        namespaces={
            "session_state": NamespaceEntry(
                content={
                    "last_intent": "setup",
                    "last_matched_rule": "setup.for_material",
                    "last_parameters": {"process": "MIG"},
                    "last_updated": datetime.now(timezone.utc).isoformat(),
                },
                version=1, updated_at_iso=None,
            ),
        },
    )

    # Lightweight TurnResult stub — enough fields for build_turn_trace.
    from app.agents.orchestrator import TurnResult
    plan = Plan(
        intent=Intent.SETUP, output_type=OutputType.CONFIGURATOR,
        skill="setup.md", confidence=0.85,
        raw_question="and for TIG?",
    )
    result = TurnResult(
        plan=plan, evidence=Evidence(), response=None,
        memory=snap, duration_ms=0,
        budget={"stages": []},
    )
    trace = _trace.build_turn_trace(result, question="and for TIG?", session_id="s-tr-11")

    assert trace["memory"] is not None
    fu = trace["memory"]["followup"]
    assert fu is not None
    assert fu["is_followup"] is True
    assert fu["confidence"] >= 0.5
    assert "pronoun_open" in fu["signals"]
    # Inherited parameters merged memory + current.
    assert fu["inherited_parameters"]["process"] == "TIG"


def test_trace_memory_block_followup_is_null_on_empty_memory(tmp_path):
    """Empty memory + neutral question → followup classification is
    still present in the trace but with is_followup=False."""
    from app.agents import _memory, _trace
    from app.agents.orchestrator import TurnResult
    from app.schemas.agent import Intent, OutputType, Plan, Evidence

    snap = _memory.MemorySnapshot(session_id="s-neutral", namespaces={})
    plan = Plan(
        intent=Intent.DUTY_CYCLE, output_type=OutputType.CALCULATOR,
        skill="duty_cycle.md", confidence=0.85,
        raw_question="MIG duty cycle?",
    )
    result = TurnResult(
        plan=plan, evidence=Evidence(), response=None,
        memory=snap, duration_ms=0, budget={"stages": []},
    )
    trace = _trace.build_turn_trace(result, question="MIG duty cycle?", session_id="s-neutral")
    fu = trace["memory"]["followup"]
    assert fu is not None
    assert fu["is_followup"] is False
    assert fu["signals"] == []


# ── memory.op structured log lines ─────────────────────────────────────────

def test_view_emits_one_memory_op_log(memory_op_logs):
    from app.agents import _memory
    _memory.clear_all_for_tests()
    try:
        _memory.view("s-view")
        records = [r for r in memory_op_logs.records if r.name == "memory.op"]
        assert len(records) == 1
        msg = records[0].getMessage()
        assert "op=view" in msg
        assert "session=s-view" in msg
    finally:
        _memory.clear_all_for_tests()


def test_insert_emits_one_memory_op_log_with_bytes(memory_op_logs):
    from app.agents import _memory
    _memory.clear_all_for_tests()
    try:
        _memory.insert("s-write", "session_state", {"last_intent": "setup"})
        records = [r for r in memory_op_logs.records if r.name == "memory.op"]
        # Exactly one write log.
        writes = [r for r in records if "op=write" in r.getMessage()]
        assert len(writes) == 1
        msg = writes[0].getMessage()
        assert "namespace=session_state" in msg
        assert "version=1" in msg
        assert "bytes=" in msg
    finally:
        _memory.clear_all_for_tests()


def test_patch_emits_write_log(memory_op_logs):
    from app.agents import _memory
    _memory.clear_all_for_tests()
    try:
        _memory.insert("s-p", "session_state", {"last_intent": "setup"})
        memory_op_logs.clear()
        _memory.patch("s-p", "session_state", {"turn_count": 2})
        records = [r for r in memory_op_logs.records if r.name == "memory.op"]
        # Patch triggers one read + one write.
        ops = [r.getMessage() for r in records]
        # At least one write event fires.
        assert any("op=write" in m for m in ops)
    finally:
        _memory.clear_all_for_tests()


def test_rejected_write_does_not_emit_success_log(memory_op_logs):
    """Validation-rejected writes must NOT emit the success log
    line — the MemoryWriteError short-circuits before the log.
    Ops analytics that count successful writes shouldn't inflate
    from rejected ones."""
    from app.agents import _memory
    _memory.clear_all_for_tests()
    try:
        with pytest.raises(_memory.MemoryWriteError):
            _memory.insert("s-rej", "user_context", {
                "verbosity_preference": "ludicrous",  # invalid
            })
        records = [
            r for r in memory_op_logs.records
            if r.name == "memory.op" and "op=write" in r.getMessage()
        ]
        assert records == []
    finally:
        _memory.clear_all_for_tests()
