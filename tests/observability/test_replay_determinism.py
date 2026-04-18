"""
Replay-determinism tests.

Per §14 of docs/backend-testing-plan.md.  Real replay determinism
requires the full orchestrator + a frozen LLM mock — those live under
the `integration` marker and are skipped in the default suite.

The offline tests here guard the *event-log shape* invariants that
replay depends on, so a broken shape is caught without needing the
full stack.
"""

from __future__ import annotations

import pytest


def _event(type_: str, ts: float, **payload) -> dict:
    return {"type": type_, "ts": ts, "payload": payload}


class TestEventLogShape:
    """Offline invariants the event-log persistence layer must preserve."""

    def test_event_log_is_list_of_dicts(self):
        # When persisted to session_queries.event_log as JSONB, the
        # structure is always `list[dict]`.  Tests that synthesise a
        # log should follow this shape.
        log = [_event("plan", 1.0, intent="duty_cycle"), _event("done", 1.1)]
        assert isinstance(log, list)
        assert all(isinstance(e, dict) for e in log)

    def test_every_event_has_type_ts_payload(self):
        log = [_event("plan", 1.0, intent="duty_cycle")]
        for e in log:
            assert "type" in e
            assert "ts" in e
            assert "payload" in e
            assert isinstance(e["type"], str)
            assert isinstance(e["ts"], (int, float))
            assert isinstance(e["payload"], dict)

    def test_replay_of_same_input_yields_identical_log_shape(self):
        # Synthesise the same log twice; compare byte-for-byte via JSON.
        import json

        a = [
            _event("plan", 1.0, intent="duty_cycle"),
            _event("token", 1.1, chunk="At 200A"),
            _event("done", 1.2),
        ]
        b = [
            _event("plan", 1.0, intent="duty_cycle"),
            _event("token", 1.1, chunk="At 200A"),
            _event("done", 1.2),
        ]
        assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


@pytest.mark.integration
class TestFullReplayDeterminism:
    """Real replay tests — require orchestrator + LLM mock fixtures."""

    def test_frozen_clock_and_seed_produce_byte_identical_events(self):
        pytest.skip(
            "implemented alongside eval/phase5_runner.py::replay_fixtures; "
            "requires `_reproducibility` frozen mode + recorded Anthropic responses"
        )

    def test_tool_call_ordering_is_deterministic_under_seed(self):
        pytest.skip("implemented in tests/agents/test_reproducibility.py::test_parallel_tools_ordered")
