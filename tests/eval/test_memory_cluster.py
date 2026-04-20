"""Phase Y-13 — session-memory eval metrics + multi-turn cluster.

Pins the additive contract for Y-13:

  * Seven new metric fields on ``Metrics`` with the expected healthy
    defaults (empty-dataset runs don't report a regression).
  * ``eval/thresholds.json::session_memory`` exists with the published
    floors — the thresholds file is the single source of truth for
    regression checks.
  * ``docs/memory_eval_cluster.json`` is well-formed, uses shared
    ``session_id`` keys so ``--sequential`` can group turns, and
    labels enough follow-up turns to move the accuracy metric.
  * The runner's ``--sequential`` flag is a callable keyword — the
    CLI parses it and ``run_eval`` accepts it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]


# ── Metrics dataclass ──────────────────────────────────────────────────────

def test_metrics_has_phase_y_fields():
    from eval.phase5_runner import Metrics
    m = Metrics(
        total=1,
        memory_read_hit_rate=0.85,
        memory_write_success_rate=0.99,
        memory_hint_promotion_rate=0.73,
        followup_detection_rate=0.62,
        followup_route_accuracy=0.92,
        claude_memory_tool_usage_rate=0.12,
        fallback_rate_delta_with_memory=0.08,
    )
    d = m.to_dict()
    assert d["memory_read_hit_rate"] == 0.85
    assert d["memory_write_success_rate"] == 0.99
    assert d["memory_hint_promotion_rate"] == 0.73
    assert d["followup_detection_rate"] == 0.62
    assert d["followup_route_accuracy"] == 0.92
    assert d["claude_memory_tool_usage_rate"] == 0.12
    assert d["fallback_rate_delta_with_memory"] == 0.08


def test_memory_metric_defaults_are_healthy():
    """Empty-dataset defaults: rates that should be "all good when
    there's no data" report 1.0, rates that should be "zero when
    off" report 0.0.  A fresh run of a pre-Y dataset must not
    trigger a regression alarm on the new floors."""
    from eval.phase5_runner import Metrics
    m = Metrics()
    assert m.memory_read_hit_rate == 0.0
    assert m.memory_write_success_rate == 1.0   # healthy when no ACCEPTs
    assert m.memory_hint_promotion_rate == 0.0
    assert m.followup_detection_rate == 0.0
    assert m.followup_route_accuracy == 1.0     # healthy when unlabelled
    assert m.claude_memory_tool_usage_rate == 0.0
    assert m.fallback_rate_delta_with_memory == 0.0


# ── thresholds.json ────────────────────────────────────────────────────────

def test_thresholds_has_session_memory_block():
    path = _REPO_ROOT / "eval" / "thresholds.json"
    data = json.loads(path.read_text())
    sm = data["session_memory"]
    assert sm["memory_read_hit_rate_min"] == 0.80
    assert sm["memory_write_success_rate_min"] == 0.98
    assert sm["memory_hint_promotion_rate_min"] == 0.70
    assert sm["followup_detection_rate_min"] == 0.60
    assert sm["followup_route_accuracy_min"] == 0.90


# ── memory_eval_cluster.json ───────────────────────────────────────────────

def test_memory_cluster_is_well_formed():
    path = _REPO_ROOT / "docs" / "memory_eval_cluster.json"
    data = json.loads(path.read_text())
    questions = data["questions"]
    # 12+ sequences targeted — count sequences via session_id set.
    session_ids = {q["session_id"] for q in questions}
    assert len(session_ids) >= 12, f"expected ≥12 sequences, got {len(session_ids)}"
    # Every entry carries the fields the runner expects.
    for q in questions:
        assert q.get("id")
        assert q.get("session_id")
        assert q.get("question")
        assert q.get("category") == "session_memory"
    # At least one turn per sequence is a labelled follow-up so the
    # accuracy metric has a denominator.
    labelled = [q for q in questions if q.get("expected_source") == "memory_followup"]
    assert len(labelled) >= 8, (
        f"need ≥8 memory_followup-labelled turns to move the metric; "
        f"got {len(labelled)}"
    )


def test_memory_cluster_turns_within_a_session_are_ordered():
    """The runner processes dataset entries in file order.  For
    sequential mode to produce meaningful metrics, every sequence's
    follow-up turn must appear AFTER its seeding turn in the file."""
    path = _REPO_ROOT / "docs" / "memory_eval_cluster.json"
    data = json.loads(path.read_text())
    seen_first: dict[str, int] = {}
    for idx, q in enumerate(data["questions"]):
        sid = q["session_id"]
        if sid not in seen_first:
            seen_first[sid] = idx
        # Follow-ups should come later than the seeding turn.
        if q.get("expected_source") == "memory_followup":
            assert idx > seen_first[sid], (
                f"follow-up {q['id']} appears before any seeding turn "
                f"in session {sid}"
            )


# ── Runner --sequential flag ───────────────────────────────────────────────

def test_run_eval_accepts_sequential_kwarg():
    """Import-level check — catches a typo that would break the CLI."""
    import inspect
    from eval.phase5_runner import run_eval
    sig = inspect.signature(run_eval)
    assert "sequential" in sig.parameters
    assert sig.parameters["sequential"].default is False


# ── y-baseline snapshot ────────────────────────────────────────────────────

def test_y_baseline_snapshot_exists_and_has_memory_fields():
    path = _REPO_ROOT / "eval" / "snapshots" / "y-baseline.json"
    data = json.loads(path.read_text())
    m = data["metrics"]
    for k in (
        "memory_read_hit_rate", "memory_write_success_rate",
        "memory_hint_promotion_rate", "followup_detection_rate",
        "followup_route_accuracy", "claude_memory_tool_usage_rate",
        "fallback_rate_delta_with_memory",
    ):
        assert k in m, f"baseline missing {k}"
