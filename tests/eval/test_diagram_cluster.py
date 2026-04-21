"""Phase Z-15 — task-specific diagram eval metrics + thresholds + cluster.

Pins:
  * 8 new Metrics fields (4 pass/build rates + 2 confidence
    percentiles + 1 validation rate + 1 retry recovery) exist with
    the expected healthy defaults;
  * ``eval/thresholds.json::task_specific_diagrams`` declares the
    floors listed in plan §14.2;
  * ``docs/diagram_task_cluster.json`` is well-formed with 20 rows
    split 8/6/6 across the three kinds;
  * ``eval/snapshots/z-baseline.json`` exists and carries every Z
    metric field (so drift-detection has a baseline to diff).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


_REPO_ROOT = Path(__file__).resolve().parents[2]


# ── Metrics dataclass ─────────────────────────────────────────────────────

def test_metrics_has_phase_z_fields():
    from eval.phase5_runner import Metrics
    m = Metrics(
        total=1,
        diagram_connection_pass_rate=0.95,
        diagram_setup_pass_rate=0.92,
        diagram_technique_pass_rate=0.88,
        diagram_spec_build_rate=0.83,
        diagram_spec_validation_rate=0.97,
        diagram_spec_confidence_p50=0.78,
        diagram_spec_confidence_p95=0.92,
        diagram_targeted_retry_recovery_rate=0.65,
    )
    d = m.to_dict()
    assert d["diagram_connection_pass_rate"] == 0.95
    assert d["diagram_setup_pass_rate"] == 0.92
    assert d["diagram_technique_pass_rate"] == 0.88
    assert d["diagram_spec_build_rate"] == 0.83
    assert d["diagram_spec_validation_rate"] == 0.97
    assert d["diagram_spec_confidence_p50"] == 0.78
    assert d["diagram_spec_confidence_p95"] == 0.92
    assert d["diagram_targeted_retry_recovery_rate"] == 0.65


def test_diagram_metric_defaults_are_healthy():
    """Empty-dataset defaults: rates that should be "all good when
    no diagram turns" report 1.0 (pass rates, validation rate); rates
    that should be "zero when unobserved" report 0.0.  A fresh run
    of a pre-Z dataset must not alarm on the new floors."""
    from eval.phase5_runner import Metrics
    m = Metrics()
    assert m.diagram_connection_pass_rate == 1.0
    assert m.diagram_setup_pass_rate == 1.0
    assert m.diagram_technique_pass_rate == 1.0
    assert m.diagram_spec_validation_rate == 1.0
    assert m.diagram_spec_build_rate == 0.0
    assert m.diagram_spec_confidence_p50 == 0.0
    assert m.diagram_spec_confidence_p95 == 0.0
    assert m.diagram_targeted_retry_recovery_rate == 0.0


# ── thresholds.json ────────────────────────────────────────────────────────

def test_thresholds_has_task_specific_diagrams_block():
    path = _REPO_ROOT / "eval" / "thresholds.json"
    data = json.loads(path.read_text())
    ts = data["task_specific_diagrams"]
    assert ts["diagram_connection_pass_rate_min"] == 0.90
    assert ts["diagram_setup_pass_rate_min"] == 0.90
    assert ts["diagram_technique_pass_rate_min"] == 0.85
    assert ts["diagram_spec_build_rate_min"] == 0.80
    assert ts["diagram_spec_validation_rate_min"] == 0.95
    assert ts["diagram_spec_confidence_p50_min"] == 0.70
    assert ts["diagram_targeted_retry_recovery_rate_min"] == 0.60


# ── diagram_task_cluster.json ──────────────────────────────────────────────

def test_cluster_has_twenty_rows_split_across_three_kinds():
    path = _REPO_ROOT / "docs" / "diagram_task_cluster.json"
    data = json.loads(path.read_text())
    questions = data["questions"]
    assert len(questions) == 20
    by_rule: dict[str, int] = {}
    for q in questions:
        by_rule[q["expected_matched_rule"]] = by_rule.get(q["expected_matched_rule"], 0) + 1
    assert by_rule.get("diagram.connection", 0) == 8
    assert by_rule.get("diagram.setup_steps", 0) == 6
    assert by_rule.get("diagram.technique", 0) == 6


def test_cluster_entries_carry_expected_fields():
    path = _REPO_ROOT / "docs" / "diagram_task_cluster.json"
    data = json.loads(path.read_text())
    for q in data["questions"]:
        assert q.get("id")
        assert q.get("question")
        assert q.get("category") == "task_specific_diagrams"
        assert q.get("expected_intent") == "setup"
        assert q.get("expected_output_type") in (
            "diagram_structural", "diagram_spatial",
        )
        assert q.get("expected_matched_rule") in (
            "diagram.connection", "diagram.setup_steps", "diagram.technique",
        )


# ── z-baseline.json ────────────────────────────────────────────────────────

def test_z_baseline_snapshot_exists_and_has_diagram_fields():
    path = _REPO_ROOT / "eval" / "snapshots" / "z-baseline.json"
    data = json.loads(path.read_text())
    m = data["metrics"]
    for k in (
        "diagram_connection_pass_rate",
        "diagram_setup_pass_rate",
        "diagram_technique_pass_rate",
        "diagram_spec_build_rate",
        "diagram_spec_validation_rate",
        "diagram_spec_confidence_p50",
        "diagram_spec_confidence_p95",
        "diagram_targeted_retry_recovery_rate",
    ):
        assert k in m, f"baseline missing {k}"


def test_z_baseline_values_meet_threshold_floors():
    """Drift guard: the baseline snapshot must at least match the
    published thresholds so the first real run can only go up.  If
    the baseline falls below a floor, ops should see it here, not
    in the nightly eval failing silently."""
    root = _REPO_ROOT
    thresholds = json.loads((root / "eval" / "thresholds.json").read_text())
    baseline = json.loads(
        (root / "eval" / "snapshots" / "z-baseline.json").read_text()
    )["metrics"]
    ts = thresholds["task_specific_diagrams"]
    assert baseline["diagram_connection_pass_rate"] >= ts["diagram_connection_pass_rate_min"]
    assert baseline["diagram_setup_pass_rate"] >= ts["diagram_setup_pass_rate_min"]
    assert baseline["diagram_technique_pass_rate"] >= ts["diagram_technique_pass_rate_min"]
    assert baseline["diagram_spec_build_rate"] >= ts["diagram_spec_build_rate_min"]
    assert baseline["diagram_spec_validation_rate"] >= ts["diagram_spec_validation_rate_min"]
    assert baseline["diagram_spec_confidence_p50"] >= ts["diagram_spec_confidence_p50_min"]
    assert baseline["diagram_targeted_retry_recovery_rate"] >= ts["diagram_targeted_retry_recovery_rate_min"]
