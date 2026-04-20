"""Phase Y-8 — document_context namespace: backfill + patch.

Covers:
  * ACCEPT turn with a document_id patches memory.document_context.
  * Second turn with document_id=None backfills from memory.
  * Caller-supplied document_id always wins over memory's value.
  * ``TurnResult.document_id_source`` reflects the provenance:
    "call" / "memory" / "none".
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
    # Y-8 requires both memory flags to exercise the backfill.
    monkeypatch.setattr(cfg, "SESSION_MEMORY_READ_ENABLED", True)
    monkeypatch.setattr(cfg, "SESSION_MEMORY_WRITE_ENABLED", True)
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


# ── Write patches document_context ─────────────────────────────────────────

def test_accept_turn_patches_document_context(fake_retrieve, fake_llm):
    fake_llm(_duty_cycle_response())
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="doc-alpha", session_id="s-ctx-1",
    )
    # Write succeeded on session_state AND document_context was patched.
    assert result.memory_write["succeeded"] is True
    assert result.memory_write["document_context_patched"] is True

    stored = _memory.read("s-ctx-1", "document_context")
    assert stored is not None
    assert stored["current_document_id"] == "doc-alpha"
    assert stored["chunk_count_at_scope"] >= 0


# ── Backfill from memory when caller omits document_id ─────────────────────

def test_second_turn_backfills_document_id_from_memory(
    fake_retrieve, fake_llm,
):
    # Turn 1 — establishes document_context.
    fake_llm(_duty_cycle_response())
    turn1 = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="doc-beta", session_id="s-ctx-2",
    )
    assert turn1.document_id_source == "call"

    # Turn 2 — document_id omitted; orchestrator backfills from memory.
    fake_llm(_duty_cycle_response())
    turn2 = orch.run_turn(
        "What about at 150 A?",
        document_id=None, session_id="s-ctx-2",
    )
    assert turn2.document_id_source == "memory"


# ── Caller-supplied document_id always wins ────────────────────────────────

def test_caller_supplied_document_id_wins_over_memory(
    fake_retrieve, fake_llm,
):
    # Seed memory with doc-alpha; caller passes doc-gamma.
    _memory.insert("s-ctx-3", "document_context", {
        "current_document_id": "doc-alpha",
    })

    fake_llm(_duty_cycle_response())
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="doc-gamma", session_id="s-ctx-3",
    )
    # Caller wins.
    assert result.document_id_source == "call"

    # After the write, document_context now reflects doc-gamma (doc-switch).
    stored = _memory.read("s-ctx-3", "document_context")
    assert stored is not None
    assert stored["current_document_id"] == "doc-gamma"


# ── No document_id anywhere ────────────────────────────────────────────────

def test_no_document_id_or_memory_reports_none_source(fake_retrieve, fake_llm):
    fake_llm(_duty_cycle_response())
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id=None, session_id="s-ctx-none",
    )
    assert result.document_id_source == "none"


# ── Flag off — no patch or backfill ────────────────────────────────────────

def test_flags_off_leaves_document_context_untouched(
    monkeypatch, fake_retrieve, fake_llm,
):
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_READ_ENABLED", False)
    monkeypatch.setattr(cfg, "SESSION_MEMORY_WRITE_ENABLED", False)

    fake_llm(_duty_cycle_response())
    orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="doc-x", session_id="s-ctx-flags-off",
    )
    # Nothing written.
    assert _memory.read("s-ctx-flags-off", "document_context") is None
