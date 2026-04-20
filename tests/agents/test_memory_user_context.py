"""Phase Y-10 — user_context preference detection + clarification
pre-fill.

Preference detection is conservative by design (≥ 3 setup-family
turns with a consistent process token before firing).  The
clarification pre-fill can use the affinity ONLY when the flag is
on — never changes routing or skill selection.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.agents import _memory, planner as pl
from app.agents._memory import MemorySnapshot, NamespaceEntry


def _snap(session_state: dict | None = None, user_context: dict | None = None) -> MemorySnapshot:
    namespaces: dict[str, NamespaceEntry] = {}
    if session_state is not None:
        namespaces["session_state"] = NamespaceEntry(
            content=dict(session_state), version=1,
            updated_at_iso=datetime.now(timezone.utc).isoformat(),
        )
    if user_context is not None:
        namespaces["user_context"] = NamespaceEntry(
            content=dict(user_context), version=1,
            updated_at_iso=datetime.now(timezone.utc).isoformat(),
        )
    return MemorySnapshot(session_id="s-test", namespaces=namespaces)


# ── detect_preference ─────────────────────────────────────────────────────

def test_detect_preference_requires_three_setup_family_turns():
    state = {
        "turn_count": 3,
        "recent_rules": [
            "setup.for_material",
            "setup.first_time",
            "specs.spec",
        ],
        "last_parameters": {"process": "TIG"},
    }
    pref = _memory.detect_preference(state)
    assert pref is not None
    assert pref["process_affinity"] == "TIG"
    assert pref["detected_from_n_turns"] == 3


def test_detect_preference_rejects_mixed_intent_history():
    state = {
        "turn_count": 3,
        "recent_rules": [
            "setup.for_material",
            "duty_cycle.math",   # not setup-family
            "setup.first_time",
        ],
        "last_parameters": {"process": "MIG"},
    }
    # Last 3 rules include duty_cycle → does NOT pass all-setup gate.
    assert _memory.detect_preference(state) is None


def test_detect_preference_rejects_without_process_parameter():
    state = {
        "turn_count": 4,
        "recent_rules": [
            "setup.for_material", "setup.first_time", "setup.gas_flow",
        ],
        "last_parameters": {"material": "mild_steel"},  # no process
    }
    assert _memory.detect_preference(state) is None


def test_detect_preference_rejects_low_turn_count():
    state = {
        "turn_count": 2,
        "recent_rules": ["setup.for_material", "setup.first_time"],
        "last_parameters": {"process": "MIG"},
    }
    assert _memory.detect_preference(state) is None


def test_detect_preference_handles_corrupt_input():
    assert _memory.detect_preference(None) is None
    assert _memory.detect_preference({}) is None
    assert _memory.detect_preference({"turn_count": "x"}) is None
    assert _memory.detect_preference({
        "turn_count": 5, "recent_rules": "not-a-list",
    }) is None


def test_detect_preference_returns_none_on_low_turn_count():
    """The primary gate is ``turn_count ≥ 3``.  recent_rules may
    be shorter due to adjacent-duplicate dedup — the turn count is
    the canonical "how much signal has accumulated" metric."""
    state = {
        "turn_count": 2,
        "recent_rules": ["setup.for_material"],
        "last_parameters": {"process": "MIG"},
    }
    assert _memory.detect_preference(state) is None


def test_detect_preference_returns_none_on_empty_recent_rules():
    state = {
        "turn_count": 5,
        "recent_rules": [],
        "last_parameters": {"process": "MIG"},
    }
    assert _memory.detect_preference(state) is None


# ── Planner clarification pre-fill — flag-gated ───────────────────────────

def test_clarification_prefill_uses_affinity_when_flag_on(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_PREFERENCES_ENABLED", True)

    # Short query triggers clarification; memory has affinity only
    # (no last_parameters.process).  The pre-fill should reference
    # the affinity.
    snapshot = _snap(
        session_state={"last_parameters": {}},  # empty
        user_context={"process_affinity": "TIG", "detected_from_n_turns": 5},
    )
    plan = pl.plan_query("xx", memory=snapshot)
    assert plan.needs_clarification is True
    q = plan.clarification_question or ""
    assert "TIG" in q
    assert "Last time" in q


def test_clarification_prefill_ignores_affinity_when_flag_off(monkeypatch):
    """Flag off: the planner's pre-fill path does NOT consult
    user_context — so the "Last time we covered …" sentence doesn't
    appear.  The baseline chip prompt still mentions TIG/MIG as
    examples, so we key the assertion on the prefill-specific copy."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_PREFERENCES_ENABLED", False)

    snapshot = _snap(
        session_state={"last_parameters": {}},
        user_context={"process_affinity": "TIG", "detected_from_n_turns": 5},
    )
    plan = pl.plan_query("xx", memory=snapshot)
    assert plan.needs_clarification is True
    q = plan.clarification_question or ""
    # Prefill prefix absent → affinity was never consulted.
    assert "Last time" not in q


def test_explicit_last_parameters_win_over_affinity(monkeypatch):
    """When both last_parameters and user_context have a process,
    last_parameters wins — it's the more recent signal."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_PREFERENCES_ENABLED", True)

    snapshot = _snap(
        session_state={"last_parameters": {"process": "MIG"}},
        user_context={"process_affinity": "TIG", "detected_from_n_turns": 5},
    )
    plan = pl.plan_query("xx", memory=snapshot)
    q = plan.clarification_question or ""
    assert "MIG" in q
    assert "TIG" not in q  # affinity didn't override


# ── Orchestrator end-to-end: preference auto-patch ─────────────────────────

def test_orchestrator_patches_user_context_on_accept_when_flag_on(
    monkeypatch, fake_retrieve, fake_llm,
):
    """After 3 consecutive setup-family ACCEPT turns, the
    orchestrator writes the detected process_affinity into
    user_context.  Achieves the multi-turn continuity the v2 plan
    called for, without adding any new routing surface."""
    from app.agents import orchestrator as orch
    from app.agents import _cache, _circuit_breaker
    import app.config as cfg

    monkeypatch.setattr(cfg, "VERIFIER_ENABLED", True)
    monkeypatch.setattr(cfg, "VERIFIER_MAX_REDOS", 1)
    monkeypatch.setattr(cfg, "AGENT_CACHE_ENABLED", False)
    monkeypatch.setattr(cfg, "SESSION_MEMORY_READ_ENABLED", True)
    monkeypatch.setattr(cfg, "SESSION_MEMORY_WRITE_ENABLED", True)
    monkeypatch.setattr(cfg, "SESSION_MEMORY_PREFERENCES_ENABLED", True)
    _cache.set_client_for_tests(None); _cache.clear_all_for_tests()
    _circuit_breaker.set_breaker_for_tests(None)
    _memory.clear_all_for_tests()

    # Pre-seed a recent_rules history with 2 setup-family turns so
    # the 3rd ACCEPT fires the detector.
    _memory.insert("s-pref", "session_state", {
        "recent_rules": ["setup.for_material", "setup.for_material"],
        "turn_count": 2,
    })

    fake_llm({
        "answer_text": "At 200 A on 240 VAC, the MIG duty cycle is 25%.",
        "citations": [{"page": 7, "section": "Specs", "chunk_id": "c1"}],
        "artifact_payload": {"duty_cycle_percent": 25},
        "safety_notes": [],
        "confidence_band": "high",
        "unresolved": [],
    })
    # Third setup.for_material query — completes the pattern.
    result = orch.run_turn(
        "What voltage for 1/4 inch mild steel in MIG?",
        document_id="d", session_id="s-pref",
    )
    assert result.memory_write["succeeded"] is True
    assert result.memory_write.get("preferences_patched") is True

    stored_pref = _memory.read("s-pref", "user_context")
    assert stored_pref is not None
    assert stored_pref["process_affinity"] == "MIG"


def test_orchestrator_does_not_patch_when_flag_off(
    monkeypatch, fake_retrieve, fake_llm,
):
    from app.agents import orchestrator as orch
    from app.agents import _cache, _circuit_breaker
    import app.config as cfg

    monkeypatch.setattr(cfg, "VERIFIER_ENABLED", True)
    monkeypatch.setattr(cfg, "VERIFIER_MAX_REDOS", 1)
    monkeypatch.setattr(cfg, "AGENT_CACHE_ENABLED", False)
    monkeypatch.setattr(cfg, "SESSION_MEMORY_READ_ENABLED", True)
    monkeypatch.setattr(cfg, "SESSION_MEMORY_WRITE_ENABLED", True)
    monkeypatch.setattr(cfg, "SESSION_MEMORY_PREFERENCES_ENABLED", False)
    _cache.set_client_for_tests(None); _cache.clear_all_for_tests()
    _circuit_breaker.set_breaker_for_tests(None)
    _memory.clear_all_for_tests()

    _memory.insert("s-noflag", "session_state", {
        "recent_rules": ["setup.for_material", "setup.for_material"],
        "turn_count": 2,
    })
    fake_llm({
        "answer_text": "x", "citations": [{"page": 7, "section": "Specs"}],
        "artifact_payload": {"duty_cycle_percent": 25},
        "confidence_band": "high",
    })
    result = orch.run_turn(
        "What voltage for 1/4 inch mild steel in MIG?",
        document_id="d", session_id="s-noflag",
    )
    assert result.memory_write.get("preferences_patched") is False
    assert _memory.read("s-noflag", "user_context") is None
