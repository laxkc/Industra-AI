"""
Trace-completeness + timestamp monotonicity tests.

Per §14 of docs/backend-testing-plan.md.  These tests work on synthetic
event logs (no orchestrator roundtrip) so they run offline and guard
the invariants that real orchestrator traces must preserve.
"""

from __future__ import annotations

import pytest

from app.schemas.agent import EventType


# ── Shared fixtures ─────────────────────────────────────────────────────────


def _event(type_: EventType, ts: float, **payload) -> dict:
    return {"type": type_.value, "ts": ts, "payload": payload}


# Canonical event sequences that the orchestrator must emit per turn,
# broken by terminal path.  These are the contract under test.

HAPPY_TURN_ACCEPT = [
    _event(EventType.PLAN,       1.000, intent="duty_cycle"),
    _event(EventType.TOOL_START, 1.050, tool="retrieve_chunks"),
    _event(EventType.TOOL_END,   1.200, tool="retrieve_chunks", ok=True),
    _event(EventType.TOOL_START, 1.210, tool="run_calculator"),
    _event(EventType.TOOL_END,   1.260, tool="run_calculator", ok=True),
    _event(EventType.EVIDENCE,   1.280, chunks=4, data_hits=1),
    _event(EventType.TOKEN,      1.350, chunk="At 200 A, "),
    _event(EventType.TOKEN,      1.400, chunk="the duty cycle is 25%."),
    _event(EventType.ARTIFACT,   1.500, has_artifact=True),
    _event(EventType.VERDICT,    1.800, action="accept", grounded=True, safety_ok=True),
    _event(EventType.DONE,       1.810),
]

REDO_THEN_ACCEPT = [
    _event(EventType.PLAN,     1.000, intent="duty_cycle"),
    _event(EventType.EVIDENCE, 1.200, chunks=3),
    _event(EventType.TOKEN,    1.300, chunk="At 200 A it is 90%."),
    _event(EventType.VERDICT,  1.600, action="redo", grounded=False),
    _event(EventType.REDO,     1.610, attempt=1),
    _event(EventType.TOKEN,    1.800, chunk="At 200 A the duty cycle is 25%."),
    _event(EventType.VERDICT,  2.000, action="accept", grounded=True),
    _event(EventType.DONE,     2.010),
]

CLARIFY_TURN = [
    _event(EventType.PLAN,          1.000, intent="general", needs_clarification=True),
    _event(EventType.CLARIFICATION, 1.100, question="Which process?"),
    _event(EventType.DONE,          1.110),
]

BLOCK_TURN = [
    _event(EventType.PLAN,     1.000, intent="safety"),
    _event(EventType.EVIDENCE, 1.200, chunks=2),
    _event(EventType.TOKEN,    1.300, chunk="You can skip PPE."),
    _event(EventType.VERDICT,  1.600, action="block"),
    _event(EventType.BLOCK,    1.610, reason="missing_safety_notes"),
    _event(EventType.DONE,     1.620),
]

ERROR_TURN = [
    _event(EventType.PLAN,  1.000),
    _event(EventType.ERROR, 1.200, message="stream failed: 502"),
]

# Phase W-13 — downgrade ladder turn.  When a diagram-quality failure
# exhausts max redos, the orchestrator emits DOWNGRADE and swaps to
# a text-with-bullets response.
DOWNGRADE_TURN = [
    _event(EventType.PLAN,      1.000, intent="troubleshooting", output_type="flowchart"),
    _event(EventType.EVIDENCE,  1.200, chunks=6),
    _event(EventType.TOKEN,     1.300, stage="reasoning", summary="walk steps"),
    _event(EventType.VERDICT,   1.500, action="redo", reason="flowchart_too_sparse:3"),
    _event(EventType.REDO,      1.510, attempt=1),
    _event(EventType.VERDICT,   1.800, action="accept",
           reason="flowchart_too_sparse:3_after_max_redos"),
    _event(EventType.DOWNGRADE, 1.810, rung=4, **{"from": "flowchart"},
           to="text", note="Couldn't render as requested."),
    _event(EventType.TOKEN,     1.900, answer_text="Bulleted explanation…"),
    _event(EventType.DONE,      1.910),
]


# ── Trace-completeness ──────────────────────────────────────────────────────


class TestTraceCompleteness:
    """Every expected event type appears in the log, in the right order."""

    def test_happy_turn_has_plan_evidence_verdict_done(self):
        types = [e["type"] for e in HAPPY_TURN_ACCEPT]
        assert "plan" in types
        assert "evidence" in types
        assert "verdict" in types
        assert "done" in types
        # Plan is always first
        assert types[0] == "plan"
        # Done is always last
        assert types[-1] == "done"

    def test_happy_turn_every_tool_start_has_tool_end(self):
        starts = [e for e in HAPPY_TURN_ACCEPT if e["type"] == "tool_start"]
        ends = [e for e in HAPPY_TURN_ACCEPT if e["type"] == "tool_end"]
        assert len(starts) == len(ends)
        # Pair up by tool name
        start_tools = [e["payload"]["tool"] for e in starts]
        end_tools = [e["payload"]["tool"] for e in ends]
        assert sorted(start_tools) == sorted(end_tools)

    def test_redo_turn_has_redo_event_before_second_verdict(self):
        types = [e["type"] for e in REDO_THEN_ACCEPT]
        first_verdict_idx = types.index("verdict")
        redo_idx = types.index("redo")
        second_verdict_idx = types.index("verdict", first_verdict_idx + 1)
        assert first_verdict_idx < redo_idx < second_verdict_idx

    def test_clarify_terminal_has_no_verdict(self):
        types = [e["type"] for e in CLARIFY_TURN]
        # Planner-driven clarification short-circuits; no verdict event.
        assert "verdict" not in types
        assert "clarification" in types
        assert types[-1] == "done"

    def test_block_turn_has_block_event_and_done(self):
        types = [e["type"] for e in BLOCK_TURN]
        assert "block" in types
        # block precedes done
        assert types.index("block") < types.index("done")

    def test_error_turn_terminates_on_error(self):
        types = [e["type"] for e in ERROR_TURN]
        assert types[-1] == "error"
        # Error is terminal: no done after it
        assert "done" not in types


# ── Timestamp monotonicity ──────────────────────────────────────────────────


class TestTimestampMonotonicity:
    """Event timestamps never go backwards within a turn."""

    @pytest.mark.parametrize(
        "trace",
        [HAPPY_TURN_ACCEPT, REDO_THEN_ACCEPT, CLARIFY_TURN, BLOCK_TURN, ERROR_TURN],
        ids=["accept", "redo_then_accept", "clarify", "block", "error"],
    )
    def test_timestamps_non_decreasing(self, trace):
        for a, b in zip(trace, trace[1:]):
            assert a["ts"] <= b["ts"], (
                f"non-monotonic: {a['type']}@{a['ts']} → {b['type']}@{b['ts']}"
            )


# ── Event-type coverage vs schema ───────────────────────────────────────────


class TestEventTypeCoverage:
    """The union of all canonical traces exercises every `EventType` at least once."""

    def test_every_event_type_appears_somewhere(self):
        all_traces = [
            HAPPY_TURN_ACCEPT,
            REDO_THEN_ACCEPT,
            CLARIFY_TURN,
            BLOCK_TURN,
            ERROR_TURN,
            DOWNGRADE_TURN,
        ]
        seen = set()
        for trace in all_traces:
            for e in trace:
                seen.add(e["type"])

        # Every EventType enum member must appear in at least one canonical trace.
        expected = {et.value for et in EventType}
        missing = expected - seen
        assert not missing, f"event types missing from canonical traces: {missing}"


# ── Terminal-state rules ────────────────────────────────────────────────────


class TestTerminalStateRules:
    """Per api.md §8.2, a stream is done after done|error|block|clarification."""

    def _is_terminal(self, et: str) -> bool:
        return et in {"done", "error", "block", "clarification"}

    @pytest.mark.parametrize(
        "trace",
        [HAPPY_TURN_ACCEPT, REDO_THEN_ACCEPT, CLARIFY_TURN, BLOCK_TURN, ERROR_TURN],
        ids=["accept", "redo_then_accept", "clarify", "block", "error"],
    )
    def test_trace_ends_on_terminal(self, trace):
        last = trace[-1]
        assert self._is_terminal(last["type"]), (
            f"trace did not end on a terminal event: {last['type']}"
        )

    @pytest.mark.parametrize(
        "trace",
        [HAPPY_TURN_ACCEPT, REDO_THEN_ACCEPT, CLARIFY_TURN, BLOCK_TURN, ERROR_TURN],
        ids=["accept", "redo_then_accept", "clarify", "block", "error"],
    )
    def test_no_events_after_terminal(self, trace):
        # No terminal event may appear mid-trace with subsequent events.
        for i, e in enumerate(trace[:-1]):
            # Redo is NOT terminal; it's a re-run marker.
            if e["type"] in {"block", "error", "clarification"}:
                # For clarify/block traces, the only legal follow-up is `done`.
                remaining = [x["type"] for x in trace[i + 1:]]
                assert all(t in {"done"} for t in remaining), (
                    f"events after terminal {e['type']}: {remaining}"
                )
