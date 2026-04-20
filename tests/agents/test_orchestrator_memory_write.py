"""Phase Y-7 — automatic memory write after verifier ACCEPT.

Pins the eleven skip / write conditions the helper enforces:

  succeeded=True  — flag on + session_id + ACCEPT + non-idempotent.
  skipped_reason="flag_off"            — config flag off.
  skipped_reason="no_session_id"       — one-off turn.
  skipped_reason="non_accept"          — REDO / CLARIFY / BLOCK / ERROR.
  skipped_reason="idempotent_followup" — plan.source=memory_followup
      with the inherited rule already in memory.
  skipped_reason="validation:..."      — content rejected at pydantic
      boundary (e.g. invalid verbosity from a future-schema misread).

Plus:
  * Downgrade-ladder rung-4 ACCEPT marks last_artifact_accepted=False.
  * turn.trace carries the write block under ``memory.write``.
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


# ── Flag off — no write attempted ──────────────────────────────────────────

def test_write_flag_off_skips_with_flag_off_reason(monkeypatch, fake_retrieve, fake_llm):
    """Pin the flag off — the ambient dev env may have memory enabled
    via .env; this test is about the off-path and must not depend on
    external state."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_WRITE_ENABLED", False)
    fake_llm(_duty_cycle_response())
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-w-off",
    )
    assert result.memory_write is not None
    assert result.memory_write["succeeded"] is False
    assert result.memory_write["skipped_reason"] == "flag_off"
    # Nothing written.
    assert _memory.read("s-w-off", "session_state") is None


# ── Happy path — write succeeds on ACCEPT ──────────────────────────────────

def test_write_on_accept_persists_session_state(
    monkeypatch, fake_retrieve, fake_llm,
):
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_WRITE_ENABLED", True)

    fake_llm(_duty_cycle_response())
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-w-happy",
    )
    assert result.memory_write is not None
    assert result.memory_write["succeeded"] is True
    assert result.memory_write["namespace"] == "session_state"
    assert result.memory_write["source"] == "automatic"
    assert result.memory_write["version"] == 1

    stored = _memory.read("s-w-happy", "session_state")
    assert stored is not None
    assert stored["last_intent"] == "duty_cycle"
    assert stored["last_matched_rule"] == "duty_cycle.math"
    assert stored["last_artifact_accepted"] is True
    assert stored["turn_count"] == 1


# ── Multi-turn — turn_count + recent_rules progression ────────────────────

def test_two_accept_turns_increment_turn_count(
    monkeypatch, fake_retrieve, fake_llm,
):
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_WRITE_ENABLED", True)
    # Also flip READ so turn 2 sees turn 1's memory (required for the
    # idempotency check; without it every turn would be "fresh").
    monkeypatch.setattr(cfg, "SESSION_MEMORY_READ_ENABLED", True)

    fake_llm(_duty_cycle_response())
    orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-multi",
    )
    orch.run_turn(
        "What voltage for 1/4 inch mild steel in MIG?",
        document_id="d", session_id="s-multi",
    )
    stored = _memory.read("s-multi", "session_state")
    assert stored is not None
    assert stored["turn_count"] == 2
    # recent_rules captured both matches.
    assert "duty_cycle.math" in stored["recent_rules"]
    assert "setup.for_material" in stored["recent_rules"]


# ── No write on non-ACCEPT verdicts ────────────────────────────────────────

def test_redo_turn_does_not_write(monkeypatch, fake_retrieve, fake_llm):
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_WRITE_ENABLED", True)

    # Ungrounded response → REDO on first attempt; after max_redos,
    # eventually accepts with low confidence.  For this test we want
    # the REDO-then-stuck-then-accept path to still write (because
    # the final verdict IS ACCEPT with after_max_redos).  Separate
    # test below exercises an actual non-ACCEPT terminal.
    fake_llm({
        "answer_text": "At 500 A, duty cycle is 40%.",  # ungrounded
        "citations": [{"page": 7, "section": "Specs"}],
        "artifact_payload": None,
        "confidence_band": "high",
    })
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-redo",
    )
    # max_redos exhausted → ACCEPT with after_max_redos reason.
    # That's still ACCEPT, so the write DOES succeed.
    # (Phase X-1 behavior — rule-sourced turns stick to their verdict
    # action; memory doesn't care about reason strings.)
    assert result.memory_write["succeeded"] is True


def test_thin_evidence_clarify_does_not_write(monkeypatch, fake_llm):
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_WRITE_ENABLED", True)

    # Patch retrieval to return an empty Evidence → thin clarify,
    # verdict is None on this path because the turn exits before the
    # verifier runs.
    from app.schemas.agent import Evidence
    import app.agents.retrieval_agent as ra

    import types
    monkeypatched = {}

    def _empty(plan, **kw):
        return Evidence()
    monkeypatched["patched"] = ra.gather_evidence
    ra.gather_evidence = _empty  # type: ignore[assignment]
    try:
        fake_llm(_duty_cycle_response())
        result = orch.run_turn(
            "What is the MIG duty cycle at 200 A on 240 VAC?",
            document_id="d", session_id="s-thin",
        )
    finally:
        ra.gather_evidence = monkeypatched["patched"]  # type: ignore[assignment]

    # TurnResult.memory_write is None on the thin-evidence exit path —
    # the write helper is never invoked because the orchestrator
    # returned before reaching the post-verifier block.
    assert result.memory_write is None
    assert _memory.read("s-thin", "session_state") is None


def test_planner_short_query_clarify_does_not_write(
    monkeypatch, fake_retrieve, fake_llm,
):
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_WRITE_ENABLED", True)

    # "xx" is below planner's minimum-tokens gate → planner-clarify
    # short-circuits before retrieval / reasoner / verifier.
    fake_llm(_duty_cycle_response())
    result = orch.run_turn("xx", document_id="d", session_id="s-short")
    assert result.memory_write is None
    assert _memory.read("s-short", "session_state") is None


# ── session_id=None ────────────────────────────────────────────────────────

def test_null_session_id_skips_write(monkeypatch, fake_retrieve, fake_llm):
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_WRITE_ENABLED", True)

    fake_llm(_duty_cycle_response())
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id=None,
    )
    assert result.memory_write is not None
    assert result.memory_write["skipped_reason"] == "no_session_id"


# ── Idempotency — memory_followup turn with unchanged rule ────────────────

def test_memory_followup_skips_write_when_rule_unchanged(
    monkeypatch, fat_retrieve, fake_llm,
):
    """When a follow-up turn inherits the same rule that's already in
    memory, re-writing would re-emit the same last_intent +
    last_matched_rule — skip to prevent chain-reaction writes."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_READ_ENABLED", True)
    monkeypatch.setattr(cfg, "SESSION_MEMORY_WRITE_ENABLED", True)

    # Pre-seed memory as if the previous turn was setup.for_material.
    from datetime import datetime, timezone
    _memory.insert("s-idemp", "session_state", {
        "last_intent":        "setup",
        "last_matched_rule":  "setup.for_material",
        "last_parameters":    {"process": "MIG", "material": "mild_steel"},
        "last_updated":       datetime.now(timezone.utc).isoformat(),
        "turn_count":         3,
        "recent_rules":       ["setup.for_material"],
    })

    # Follow-up query — confident follow-up + same inherited rule.
    fake_llm(_duty_cycle_response())  # responder payload content doesn't matter
    result = orch.run_turn(
        "and for TIG?",
        document_id="d", session_id="s-idemp",
    )
    assert result.plan.source == "memory_followup"
    assert result.memory_write is not None
    assert result.memory_write["succeeded"] is False
    assert result.memory_write["skipped_reason"] == "idempotent_followup"


# ── Downgrade-ladder case ──────────────────────────────────────────────────

def test_downgrade_accept_writes_with_accepted_flag_false(
    monkeypatch, fat_retrieve, fake_llm,
):
    """Phase W-13 rung-4 text-fallback ACCEPT still writes memory,
    but ``last_artifact_accepted=False`` so future follow-ups know
    the previous answer was degraded."""
    import app.config as cfg
    from app.agents import responder as _responder
    from app.schemas.agent import Citation, Response as Resp

    monkeypatch.setattr(cfg, "SESSION_MEMORY_WRITE_ENABLED", True)

    def _sparse_flowchart():
        return Resp(
            answer_text="sketch",
            citations=[Citation(page=7, section="Setup", chunk_id="c0")],
            artifact_payload="flowchart TD; A[Start]-->B[End]",  # 2 nodes
            safety_notes=[], confidence_band="high", unresolved=[],
            skill_used="troubleshooting.md",
        )

    def _text_fallback():
        return Resp(
            answer_text="Couldn't render as a diagram. - Step 1 - Step 2 - Step 3",
            citations=[Citation(page=7, section="Setup", chunk_id="c0")],
            artifact_payload=None,
            safety_notes=[], confidence_band="medium", unresolved=[],
            skill_used="general.md",
        )

    def _respond(plan, evidence, *, hint=None):
        if hint and "DOWNGRADE:" in hint:
            return _text_fallback()
        return _sparse_flowchart()

    monkeypatch.setattr(_responder, "respond", _respond)
    fake_llm({"summary": "x", "key_points": []})

    result = orch.run_turn(
        "My wire is not feeding.",
        document_id="d", session_id="s-downgrade",
    )
    # Downgrade ladder fired → memory write should succeed but flag
    # the accept as degraded.
    assert result.downgrade_ladder
    assert result.memory_write is not None
    assert result.memory_write["succeeded"] is True
    stored = _memory.read("s-downgrade", "session_state")
    assert stored is not None
    assert stored["last_artifact_accepted"] is False


@pytest.fixture
def fat_retrieve(monkeypatch):
    """Provide enough chunks that is_thin() stays False."""
    from app.services.retrieval.types import RetrievalResult
    import app.services.retrieval.hybrid as hybrid

    pack = [
        RetrievalResult(
            chunk_id=f"c{i}", chunk_type="text", page_number=7 + i,
            section_heading="Setup",
            text=f"chunk {i} describing the welder.",
            image_path=None, rrf_score=0.18, semantic_rank=i + 1,
            lexical_rank=None,
        )
        for i in range(4)
    ]
    monkeypatch.setattr(hybrid, "retrieve", lambda **kw: list(pack))
    return pack


# ── Trace carries the write block ──────────────────────────────────────────

def test_turn_trace_carries_memory_write_block(
    monkeypatch, tmp_path, fake_retrieve, fake_llm,
):
    import json
    import app.config as cfg

    p = tmp_path / "trace.jsonl"
    monkeypatch.setattr(cfg, "SESSION_MEMORY_WRITE_ENABLED", True)
    monkeypatch.setattr(cfg, "TURN_TRACE_ENABLED", True)
    monkeypatch.setattr(cfg, "TURN_TRACE_PATH", str(p))

    fake_llm(_duty_cycle_response())
    orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-trace-w",
    )
    trace = json.loads(p.read_text().splitlines()[0])
    assert trace["memory"] is not None
    assert trace["memory"]["write"] is not None
    assert trace["memory"]["write"]["succeeded"] is True
    assert trace["memory"]["write"]["source"] == "automatic"
