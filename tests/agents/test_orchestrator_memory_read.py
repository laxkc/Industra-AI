"""Phase Y-3 — automatic memory read at run_turn step 0.

Pins the four invariants of the read hook:
  * Flag off → empty snapshot (no DB / backend access).
  * Flag on + populated row → snapshot carried on ``TurnResult.memory``.
  * ``session_id=None`` → empty snapshot regardless of flag.
  * The ``turn.trace`` memory block reflects what was loaded.
"""

from __future__ import annotations

import pytest

from app.agents import orchestrator as orch
from app.agents import _cache, _circuit_breaker, _memory


@pytest.fixture(autouse=True)
def enable_verifier(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "VERIFIER_ENABLED", True)
    monkeypatch.setattr(cfg, "VERIFIER_MAX_REDOS", 1)
    monkeypatch.setattr(cfg, "AGENT_CACHE_ENABLED", False)
    yield


@pytest.fixture(autouse=True)
def fresh_caches():
    _cache.set_client_for_tests(None)
    _cache.clear_all_for_tests()
    _circuit_breaker.set_breaker_for_tests(None)
    _memory.clear_all_for_tests()
    yield
    _cache.set_client_for_tests(None)
    _circuit_breaker.set_breaker_for_tests(None)
    _memory.clear_all_for_tests()


def _duty_cycle_response():
    return {
        "answer_text": "At 200 A on 240 VAC, the MIG duty cycle is 25%.",
        "citations": [{"page": 7, "section": "Specs", "chunk_id": "c1"}],
        "artifact_payload": {"duty_cycle_percent": 25},
        "safety_notes": [],
        "confidence_band": "high",
        "unresolved": [],
    }


# ── Flag off (the default) ─────────────────────────────────────────────────

def test_read_flag_off_yields_empty_snapshot(monkeypatch, fake_retrieve, fake_llm):
    """With the read flag off, every turn sees an empty snapshot on
    ``TurnResult.memory`` regardless of what's in the memory backend.
    Pinning the flag to False explicitly — the ambient env may enable
    memory in dev shells, and this test is about the off-path."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_READ_ENABLED", False)
    # Pre-populate memory; the orchestrator must not read it.
    _memory.insert("s1", "session_state", {"last_intent": "setup"})

    fake_llm(_duty_cycle_response())
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s1",
    )
    assert result.memory is not None
    assert result.memory.is_empty
    assert result.memory.session_state is None


# ── Flag on + populated ────────────────────────────────────────────────────

def test_read_flag_on_carries_snapshot_on_turnresult(
    monkeypatch, fake_retrieve, fake_llm,
):
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_READ_ENABLED", True)

    _memory.insert("s-mem-1", "session_state", {
        "last_intent": "setup",
        "last_matched_rule": "setup.first_time",
        "last_parameters": {"process": "MIG"},
        "turn_count": 2,
    })

    fake_llm(_duty_cycle_response())
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-mem-1",
    )
    assert result.memory is not None
    assert not result.memory.is_empty
    assert result.memory.session_state is not None
    assert result.memory.session_state["last_intent"] == "setup"
    assert result.memory.session_state["last_parameters"]["process"] == "MIG"


def test_read_flag_on_with_empty_backend_yields_empty_snapshot(
    monkeypatch, fake_retrieve, fake_llm,
):
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_READ_ENABLED", True)

    fake_llm(_duty_cycle_response())
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-empty",
    )
    assert result.memory is not None
    assert result.memory.is_empty


# ── session_id=None path ───────────────────────────────────────────────────

def test_read_flag_on_with_null_session_yields_empty(
    monkeypatch, fake_retrieve, fake_llm,
):
    """One-off turns without a session get an empty snapshot — the
    orchestrator must not fabricate a key."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_READ_ENABLED", True)

    fake_llm(_duty_cycle_response())
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id=None,
    )
    assert result.memory is not None
    assert result.memory.session_id is None
    assert result.memory.is_empty


# ── Trace reflects the read ────────────────────────────────────────────────

def test_turn_trace_memory_block_reflects_loaded_snapshot(
    monkeypatch, tmp_path, fake_retrieve, fake_llm,
):
    import json
    import app.config as cfg
    p = tmp_path / "trace.jsonl"
    monkeypatch.setattr(cfg, "SESSION_MEMORY_READ_ENABLED", True)
    monkeypatch.setattr(cfg, "TURN_TRACE_ENABLED", True)
    monkeypatch.setattr(cfg, "TURN_TRACE_PATH", str(p))

    _memory.insert("s-trace", "session_state", {"last_intent": "setup"})

    fake_llm(_duty_cycle_response())
    orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-trace",
    )
    line = json.loads(p.read_text().splitlines()[0])
    assert line["memory"] is not None
    assert line["memory"]["read"]["namespaces_loaded"] == ["session_state"]
    assert line["memory"]["read"]["is_empty"] is False
    assert line["memory"]["read"]["bytes_total"] > 0


def test_turn_trace_memory_block_when_flag_off_is_empty_snapshot(
    monkeypatch, tmp_path, fake_retrieve, fake_llm,
):
    import json
    import app.config as cfg
    p = tmp_path / "trace.jsonl"
    # Read flag off — but TurnResult.memory is still an empty snapshot,
    # and the trace reflects that shape (not null).
    monkeypatch.setattr(cfg, "SESSION_MEMORY_READ_ENABLED", False)
    monkeypatch.setattr(cfg, "TURN_TRACE_ENABLED", True)
    monkeypatch.setattr(cfg, "TURN_TRACE_PATH", str(p))

    fake_llm(_duty_cycle_response())
    orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-off",
    )
    line = json.loads(p.read_text().splitlines()[0])
    assert line["memory"] is not None
    assert line["memory"]["read"]["namespaces_loaded"] == []
    assert line["memory"]["read"]["is_empty"] is True
