"""Phase E — per-turn cost telemetry tests.

Verifies that:
  - ``estimate_cost_usd`` computes the right number for known inputs
  - ``cache_hit_rate`` returns 0.0 on a no-cache turn and reads/total on a
    cached turn
  - ``answer_turn`` populates ``result.cost_metrics`` even on the
    early-return paths (unclear intent, no document)
  - ``turn_usage_sink`` ContextVar accumulates across nested Claude calls
    inside one turn and stays isolated from concurrent turns
"""
from __future__ import annotations

import pytest

from app import claude as claude_mod
from app.responder import (
    answer_turn,
    cache_hit_rate,
    estimate_cost_usd,
)


def test_estimate_cost_input_only():
    """6K input + 1K output @ Haiku 4.5 = $0.0088."""
    cost = estimate_cost_usd(
        {"input_tokens": 6000, "output_tokens": 1000,
         "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
        "claude-haiku-4-5-20251001",
    )
    # 6000 * 0.80 + 1000 * 4.00 = 4800 + 4000 = 8800 / 1M = 0.0088
    assert cost == pytest.approx(0.0088, abs=1e-6)


def test_estimate_cost_with_caching():
    """Cache write (1×) + cache read (3×) of 6K + 1.5K fresh + 4K out."""
    cost = estimate_cost_usd(
        {"input_tokens": 1500, "output_tokens": 4000,
         "cache_creation_input_tokens": 6000, "cache_read_input_tokens": 18000},
        "claude-haiku-4-5-20251001",
    )
    # 1500*0.80 + 4000*4.00 + 6000*1.00 + 18000*0.08
    # = 1200 + 16000 + 6000 + 1440 = 24640 / 1M = 0.02464
    assert cost == pytest.approx(0.02464, abs=1e-6)


def test_estimate_cost_unknown_model_falls_back_to_haiku():
    """Defensive: unknown model id should not raise; falls back to Haiku
    pricing so telemetry approximates instead of failing."""
    a = estimate_cost_usd({"input_tokens": 1000, "output_tokens": 0,
                           "cache_creation_input_tokens": 0,
                           "cache_read_input_tokens": 0}, "claude-mystery-99")
    b = estimate_cost_usd({"input_tokens": 1000, "output_tokens": 0,
                           "cache_creation_input_tokens": 0,
                           "cache_read_input_tokens": 0}, "claude-haiku-4-5-20251001")
    assert a == b


def test_cache_hit_rate_no_cache():
    assert cache_hit_rate({"cache_creation_input_tokens": 0,
                           "cache_read_input_tokens": 0}) == 0.0


def test_cache_hit_rate_partial():
    """3 reads, 1 write of equal size → 0.75."""
    assert cache_hit_rate({"cache_creation_input_tokens": 6000,
                           "cache_read_input_tokens": 18000}) == 0.75


class _FakeUsage:
    """Mimics the Anthropic response.usage shape so _emit_usage extracts
    the four counters via getattr()."""
    def __init__(self, ipt=0, opt=0, cwt=0, crt=0):
        self.input_tokens = ipt
        self.output_tokens = opt
        self.cache_creation_input_tokens = cwt
        self.cache_read_input_tokens = crt


def test_turn_usage_sink_accumulates_across_calls():
    """ContextVar sink installed at orchestrator level should aggregate
    usage from every Claude call inside the with-block."""
    seen: list[dict] = []

    def sink(counters: dict[str, int]) -> None:
        seen.append(dict(counters))

    with claude_mod.turn_usage_sink(sink):
        # Simulate three calls reporting usage.
        from app.claude.client import _emit_usage
        _emit_usage(None, _FakeUsage(ipt=100, opt=10))
        _emit_usage(None, _FakeUsage(ipt=200, opt=20, crt=500))
        _emit_usage(None, _FakeUsage(ipt=50, opt=5, cwt=300))

    assert len(seen) == 3
    assert seen[0]["input_tokens"] == 100
    assert seen[1]["cache_read_input_tokens"] == 500
    assert seen[2]["cache_creation_input_tokens"] == 300


def test_turn_usage_sink_resets_on_exit():
    """After the with-block exits, the sink is no longer notified."""
    seen: list[dict] = []
    with claude_mod.turn_usage_sink(lambda c: seen.append(c)):
        from app.claude.client import _emit_usage
        _emit_usage(None, _FakeUsage(ipt=1))
    # Outside the block — should not append.
    from app.claude.client import _emit_usage
    _emit_usage(None, _FakeUsage(ipt=999))
    assert len(seen) == 1


class _NoOpClient:
    """Returns None for every call — exercises the unclear/template paths
    without scripting a full conversation."""
    def tool_call(self, system, user, tool, **kw):
        return None

    def tool_call_with_memory(self, system, user, tool, memory_tool, **kw):
        return None, "no_progress"


def test_cost_metrics_populated_on_unclear_intent_early_return(monkeypatch):
    """Unclear-intent path returns early, but cost_metrics must still be
    populated (with zeros from the fake client) — the wrapper sets them
    after _run_turn regardless of the exit path."""
    claude_mod.set_client(_NoOpClient())
    try:
        # _detect_intent returns None → defaults to "question" — force "unclear"
        # by patching the detector.
        from app.responder import intent as intent_mod
        monkeypatch.setattr(intent_mod, "_detect_intent", lambda q, h=None: "unclear")
        result = answer_turn(
            question="??",
            session_id="s", document_id=None, history=[],
        )
        assert result.cost_metrics is not None
        assert "input_tokens" in result.cost_metrics
        assert "claude_call_count" in result.cost_metrics
        assert "cost_estimate_usd" in result.cost_metrics
        assert "cache_hit_rate" in result.cost_metrics
        assert "model" in result.cost_metrics
    finally:
        claude_mod.set_client(None)


def test_cost_metrics_populated_on_no_document_early_return(monkeypatch):
    """The no-document guard path also populates cost_metrics (zeros are OK
    — the dict shape itself is what we verify here)."""
    claude_mod.set_client(_NoOpClient())
    try:
        from app.responder import intent as intent_mod
        monkeypatch.setattr(intent_mod, "_detect_intent", lambda q, h=None: "question")
        result = answer_turn(
            question="anything",
            session_id="s", document_id=None, history=[],
        )
        # No document → early return.
        assert result.error == "no_document"
        # But cost_metrics must still be present.
        assert isinstance(result.cost_metrics, dict)
        assert result.cost_metrics.get("model") is not None
    finally:
        claude_mod.set_client(None)
