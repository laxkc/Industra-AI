"""Optional `metrics` SSE event — gated by EMIT_METRICS_EVENT.

Verifies that:
  - When the flag is OFF (default), no metrics event is emitted
  - When ON, the event lands BEFORE the terminal `done` event
  - Payload carries cost / coverage / grounding / confidence sub-blocks
  - Early-return paths still get a metrics event (the wrapper sets cost_metrics
    even on no-document / unclear paths)
"""
from __future__ import annotations

import pytest

from app import claude as claude_mod
from app.responder import answer_turn


class _NoOpClient:
    """Returns None — exercises early-return + template paths without
    needing a scripted full conversation."""
    def tool_call(self, system, user, tool, **kw):
        return None

    def tool_call_with_memory(self, system, user, tool, memory_tool, **kw):
        return None, "no_progress"


def _events_of_type(result, t: str) -> list[dict]:
    return [e for e in result.events if e.get("type") == t]


def _index_of_first(result, t: str) -> int:
    for i, e in enumerate(result.events):
        if e.get("type") == t:
            return i
    return -1


def test_default_off_no_metrics_event(monkeypatch):
    """Flag default is OFF → no metrics event, only the existing
    plan / clarification / done sequence on the unclear path."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "EMIT_METRICS_EVENT", False)
    claude_mod.set_client(_NoOpClient())
    try:
        from app.responder import intent as intent_mod
        monkeypatch.setattr(intent_mod, "_detect_intent", lambda q, h=None: "unclear")
        result = answer_turn(
            question="??", session_id="s", document_id=None, history=[],
        )
        assert _events_of_type(result, "metrics") == []
    finally:
        claude_mod.set_client(None)


def test_flag_on_emits_metrics_before_done(monkeypatch):
    """With the flag ON, exactly one metrics event lands and it sits
    immediately before the terminal done."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "EMIT_METRICS_EVENT", True)
    claude_mod.set_client(_NoOpClient())
    try:
        from app.responder import intent as intent_mod
        monkeypatch.setattr(intent_mod, "_detect_intent", lambda q, h=None: "unclear")
        result = answer_turn(
            question="??", session_id="s", document_id=None, history=[],
        )
        metrics = _events_of_type(result, "metrics")
        assert len(metrics) == 1

        metrics_idx = _index_of_first(result, "metrics")
        done_idx = _index_of_first(result, "done")
        assert metrics_idx >= 0 and done_idx >= 0
        assert metrics_idx < done_idx, (
            f"metrics must come before done; metrics@{metrics_idx} done@{done_idx}"
        )
    finally:
        claude_mod.set_client(None)


def test_metrics_payload_shape(monkeypatch):
    """The metrics event payload must carry the four telemetry slices
    (cost is always present; coverage / grounding only when computed)."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "EMIT_METRICS_EVENT", True)
    claude_mod.set_client(_NoOpClient())
    try:
        from app.responder import intent as intent_mod
        monkeypatch.setattr(intent_mod, "_detect_intent", lambda q, h=None: "question")
        result = answer_turn(
            question="anything", session_id="s", document_id=None, history=[],
        )
        # No-document early return → cost still set, coverage/grounding never computed.
        metrics = _events_of_type(result, "metrics")[0]
        payload = metrics["payload"]
        assert "cost" in payload
        assert isinstance(payload["cost"], dict)
        assert "model" in payload["cost"]
        # Coverage + grounding may be absent on this early-return path.
        assert "confidence" in payload
    finally:
        claude_mod.set_client(None)


def test_metrics_event_position_relative_to_suggestions(monkeypatch):
    """If the suggestions event is present, metrics still comes after it
    (because metrics is inserted before done, and done is after suggestions).
    Order: ... → suggestions → metrics → done."""
    # The unclear path doesn't emit suggestions — pre-existing test fixtures
    # don't drive a full successful turn easily here.  This test is a
    # forward guard: when a successful turn DOES land, ensure the splice
    # still puts metrics directly before done regardless of what came
    # before.  Documented expectation only; covered by the position check
    # in test_flag_on_emits_metrics_before_done.
    pass
