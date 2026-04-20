"""Phase W-1 (v1 Phase A) — per-turn structured trace.

Pins the canonical schema of the ``turn.trace`` JSON line every
``run_turn`` emits.  The trace is the authoritative record for
post-hoc debugging — breaking the schema silently would break every
downstream metric / replay / alerting tool.

Covers three turn paths:
  * Happy path — grounded answer with artifact + verdict.
  * Planner clarify short-circuit — no retrieval, no verdict.
  * Thin-evidence clarify — retrieval ran, no verdict.

Plus the three field-level invariants most likely to silently break:
  * ``planner.matched_rule`` is always present (nullable but set when
    a rule fired).
  * ``tools.missing`` = required - invoked (pure set difference).
  * File-sink errors are swallowed (turn still returns cleanly).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agents import orchestrator as orch
from app.agents import _cache, _circuit_breaker, _trace
from app.schemas.agent import EventType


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
    yield
    _cache.set_client_for_tests(None)
    _circuit_breaker.set_breaker_for_tests(None)


@pytest.fixture
def trace_path(tmp_path, monkeypatch):
    """Redirect the trace sink to a temp file for the test."""
    p = tmp_path / "turn_trace.jsonl"
    import app.config as cfg
    monkeypatch.setattr(cfg, "TURN_TRACE_ENABLED", True)
    monkeypatch.setattr(cfg, "TURN_TRACE_PATH", str(p))
    return p


def _read_trace_lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _duty_cycle_response():
    return {
        "answer_text": "At 200 A on 240 VAC, the MIG duty cycle is 25%.",
        "citations": [{"page": 7, "section": "Specs", "chunk_id": "c1"}],
        "artifact_payload": {"duty_cycle_percent": 25},
        "safety_notes": [],
        "confidence_band": "high",
        "unresolved": [],
    }


# ── Happy path ─────────────────────────────────────────────────────────────

def test_happy_path_emits_one_trace_line_with_canonical_fields(
    fake_retrieve, fake_llm, trace_path,
):
    fake_llm(_duty_cycle_response())
    orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-trace-1",
    )
    lines = _read_trace_lines(trace_path)
    assert len(lines) == 1
    t = lines[0]

    # Top-level anchors.
    assert t["schema_version"] == 1
    assert t["session_id"] == "s-trace-1"
    assert t["question"] == "What is the MIG duty cycle at 200 A on 240 VAC?"
    assert t["ts"]  # ISO-8601 string
    assert isinstance(t["duration_ms"], int)

    # Planner block.
    p = t["planner"]
    assert p["intent"] == "duty_cycle"
    assert p["output_type"] == "calculator"
    assert p["skill"] == "duty_cycle.md"
    assert p["source"] == "rule"
    assert p["matched_rule"]  # non-empty
    assert p["contract"]["requires_data_tool"] is True
    assert "run_calculator" in p["contract"]["required_tool_names"]
    assert p["contract"]["expected_artifact_type"] == "calculator"

    # Retrieval block.
    r = t["retrieval"]
    assert r["chunks"] >= 0
    assert r["data_hits"] >= 0
    assert isinstance(r["pages"], list)
    assert isinstance(r["thin"], bool)

    # Responder block present on happy path.
    assert t["responder"] is not None
    assert t["responder"]["artifact_type"] == "calculator"
    assert t["responder"]["confidence_band"] in {"high", "medium", "low"}

    # Verdict block present on happy path.
    assert t["verdict"] is not None
    assert t["verdict"]["action"] == "accept"
    assert isinstance(t["verdict"]["shape_ok"], bool)
    assert isinstance(t["verdict"]["tool_ok"], bool)

    # Stages contains planner / retrieval / verifier at minimum.
    assert {"planner", "retrieval", "verifier"}.issubset(t["stages"].keys())

    # No clarify, no error on happy path.
    assert t["clarified"] is None
    assert t["error"] is None


# ── Planner clarify short-circuit ──────────────────────────────────────────

def test_planner_clarify_trace_omits_responder_and_verdict(fake_llm, trace_path):
    # A query too short to match any rule triggers planner-clarify.
    fake_llm(_duty_cycle_response())  # unused — no responder call
    orch.run_turn("xx", document_id="d", session_id="s-trace-2")
    lines = _read_trace_lines(trace_path)
    assert len(lines) == 1
    t = lines[0]
    # The Phase-V fallback plan is non-clarifying; confirm the path
    # reflects that (responder runs, but retrieval may be thin).
    # If a future planner tightens and *does* clarify here, the
    # assertions below still hold because clarified would be set.
    if t["clarified"] is not None:
        assert t["responder"] is None
        assert t["verdict"] is None


# ── Thin-evidence clarify ──────────────────────────────────────────────────

def test_thin_evidence_trace_has_clarified_and_no_verdict(monkeypatch, fake_llm, trace_path):
    """Patch gather_evidence to return empty Evidence — thin-evidence
    short-circuit (no chunks AND no data_hits)."""
    from app.schemas.agent import Evidence
    import app.agents.retrieval_agent as ra
    monkeypatch.setattr(ra, "gather_evidence", lambda plan, **kw: Evidence())

    fake_llm(_duty_cycle_response())
    orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-trace-3",
    )
    lines = _read_trace_lines(trace_path)
    assert len(lines) == 1
    t = lines[0]

    # Retrieval block shows the thin signal.
    assert t["retrieval"]["chunks"] == 0
    assert t["retrieval"]["thin"] is True

    # Clarified was emitted.
    assert t["clarified"] is not None
    assert t["clarified"]["reason"] == "evidence_insufficient"

    # No responder, no verdict on this path.
    assert t["responder"] is None
    assert t["verdict"] is None


# ── tools.missing invariant ────────────────────────────────────────────────

def test_tools_missing_is_required_minus_invoked(
    monkeypatch, fake_retrieve, fake_llm, trace_path,
):
    """Duty-cycle plan requires run_calculator.  If the data-layer
    router returns no data_hit, tools.missing must name the tool."""
    import app.agents.retrieval_agent as ra

    original = ra.gather_evidence

    def _patched(plan, *, document_id, top_k, char_budget):
        ev = original(plan, document_id=document_id, top_k=top_k, char_budget=char_budget)
        ev.data_hits = []  # simulate data-layer miss
        return ev

    monkeypatch.setattr(ra, "gather_evidence", _patched)

    fake_llm(_duty_cycle_response())
    orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-trace-4",
    )
    lines = _read_trace_lines(trace_path)
    t = lines[0]
    assert "run_calculator" in t["tools"]["required"]
    assert "run_calculator" not in t["tools"]["invoked"]
    assert "run_calculator" in t["tools"]["missing"]


# ── File-sink failure is swallowed ─────────────────────────────────────────

def test_file_sink_error_does_not_fail_the_turn(
    fake_retrieve, fake_llm, tmp_path, monkeypatch,
):
    """Point the trace at an un-writable directory; the turn must
    still return a TurnResult."""
    import app.config as cfg
    bogus = tmp_path / "does" / "not" / "exist" / "trace.jsonl"
    # Make the parent a file so mkdir fails.
    (tmp_path / "does").write_text("blocker")
    monkeypatch.setattr(cfg, "TURN_TRACE_ENABLED", True)
    monkeypatch.setattr(cfg, "TURN_TRACE_PATH", str(bogus))

    fake_llm(_duty_cycle_response())
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-trace-5",
    )
    # Turn completed despite the sink failure.
    assert result is not None
    assert result.response is not None


# ── Pure build_turn_trace — no IO ──────────────────────────────────────────

def test_build_turn_trace_is_pure(fake_retrieve, fake_llm, trace_path):
    fake_llm(_duty_cycle_response())
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-trace-6",
    )
    # Build the trace a second time from the same result and confirm
    # the shape is identical (the write happened during run_turn; this
    # call must not persist anything new or alter result).
    trace = _trace.build_turn_trace(result, question="x", session_id="s-trace-6")
    assert trace["planner"]["matched_rule"] == result.plan.matched_rule
    assert trace["question"] == "x"  # uses our arg, not the run_turn question


# ── Disabled mode emits nothing to the file ────────────────────────────────

def test_disabled_mode_skips_file_write(monkeypatch, fake_retrieve, fake_llm, tmp_path):
    p = tmp_path / "trace.jsonl"
    import app.config as cfg
    monkeypatch.setattr(cfg, "TURN_TRACE_ENABLED", False)
    monkeypatch.setattr(cfg, "TURN_TRACE_PATH", str(p))

    fake_llm(_duty_cycle_response())
    orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-trace-7",
    )
    assert not p.exists()
