"""Phase W-15 — diagram-quality eval metrics.

Covers:
  * The 6 new ``Metrics`` fields serialise through ``to_dict``.
  * The thresholds.json ``diagram_quality`` block has the expected
    floors / ceilings.
  * The seed dataset ``docs/diagram_eval_dataset_v3.json`` is
    well-formed and covers all three subtypes.
  * The v3-baseline snapshot exists and carries the new metrics.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


_REPO_ROOT = Path(__file__).resolve().parents[2]


# ── Metrics dataclass + to_dict ─────────────────────────────────────────────

def test_metrics_carries_all_six_diagram_quality_fields():
    from eval.phase5_runner import Metrics

    m = Metrics(
        total=1,
        flowchart_quality_pass_rate=0.91,
        structural_diagram_quality_pass_rate=0.87,
        spatial_diagram_quality_pass_rate=0.78,
        structural_component_grounding_rate=0.96,
        diagram_downgrade_rate=0.08,
        spatial_svg_sanitize_violation_rate=0.02,
    )
    d = m.to_dict()
    assert d["flowchart_quality_pass_rate"] == 0.91
    assert d["structural_diagram_quality_pass_rate"] == 0.87
    assert d["spatial_diagram_quality_pass_rate"] == 0.78
    assert d["structural_component_grounding_rate"] == 0.96
    assert d["diagram_downgrade_rate"] == 0.08
    assert d["spatial_svg_sanitize_violation_rate"] == 0.02


def test_metrics_defaults_are_identity_values():
    """Empty-dataset defaults: pass rates = 1.0, downgrade / violation
    rates = 0.0 so an empty run reports "no regressions found" rather
    than all-zeros (which would look like a catastrophic failure)."""
    from eval.phase5_runner import Metrics

    m = Metrics()
    assert m.flowchart_quality_pass_rate == 1.0
    assert m.structural_diagram_quality_pass_rate == 1.0
    assert m.spatial_diagram_quality_pass_rate == 1.0
    assert m.structural_component_grounding_rate == 1.0
    assert m.diagram_downgrade_rate == 0.0
    assert m.spatial_svg_sanitize_violation_rate == 0.0


# ── thresholds.json ─────────────────────────────────────────────────────────

def test_thresholds_has_diagram_quality_block():
    path = _REPO_ROOT / "eval" / "thresholds.json"
    thr = json.loads(path.read_text(encoding="utf-8"))
    assert "diagram_quality" in thr, "W-15 must add a diagram_quality block"
    dq = thr["diagram_quality"]
    assert dq["flowchart_quality_pass_rate_min"] == 0.90
    assert dq["structural_diagram_quality_pass_rate_min"] == 0.85
    assert dq["spatial_diagram_quality_pass_rate_min"] == 0.75
    assert dq["structural_component_grounding_rate_min"] == 0.95
    assert dq["diagram_downgrade_rate_max"] == 0.10
    assert dq["spatial_svg_sanitize_violation_rate_max"] == 0.05


def test_thresholds_block_has_description():
    """Every thresholds block carries a ``_description`` so future
    readers can tell where the floor came from without spelunking."""
    path = _REPO_ROOT / "eval" / "thresholds.json"
    thr = json.loads(path.read_text(encoding="utf-8"))
    assert thr["diagram_quality"]["_description"].startswith("Phase W-15")


# ── Seed dataset ────────────────────────────────────────────────────────────

def test_seed_dataset_loads_and_has_all_three_subtypes():
    path = _REPO_ROOT / "docs" / "diagram_eval_dataset_v3.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    questions = data["questions"]
    assert len(questions) >= 12, "W-15 seeds ≥ 12 diagram questions"

    subtypes = {q.get("expected_subtype") for q in questions if q.get("expected_subtype")}
    assert {"flowchart", "structural", "spatial"}.issubset(subtypes)


def test_seed_dataset_structural_questions_have_expected_labels():
    path = _REPO_ROOT / "docs" / "diagram_eval_dataset_v3.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    structural = [q for q in data["questions"] if q.get("expected_subtype") == "structural"]
    assert len(structural) >= 3
    for q in structural:
        assert "expected_min_component_count" in q
        assert q["expected_min_component_count"] >= 4
        assert "expected_labels" in q
        assert isinstance(q["expected_labels"], list)
        assert len(q["expected_labels"]) >= 3


def test_seed_dataset_spatial_questions_have_geometric_constraints():
    path = _REPO_ROOT / "docs" / "diagram_eval_dataset_v3.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    spatial = [q for q in data["questions"] if q.get("expected_subtype") == "spatial"]
    assert len(spatial) >= 3
    for q in spatial:
        assert "expected_labels" in q
        # Geometric constraints are optional per-question (the body
        # position one doesn't need one) but >= half must have them.
    with_constraints = [q for q in spatial if q.get("expected_geometric_constraints")]
    assert len(with_constraints) >= len(spatial) // 2


def test_seed_dataset_includes_ambiguity_fixture():
    """The ambiguity detector from W-8 needs at least one dataset
    entry so ``clarify_matrix_consistency`` exercises the subtype-
    disambiguation path, not just thin-evidence."""
    path = _REPO_ROOT / "docs" / "diagram_eval_dataset_v3.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    ambig = [q for q in data["questions"] if q.get("should_clarify")]
    assert len(ambig) >= 1


# ── v3 baseline snapshot ────────────────────────────────────────────────────

def test_v3_baseline_snapshot_exists_and_has_new_metrics():
    path = _REPO_ROOT / "eval" / "snapshots" / "v3-baseline.json"
    assert path.exists(), "W-15 writes eval/snapshots/v3-baseline.json"
    snap = json.loads(path.read_text(encoding="utf-8"))
    m = snap["metrics"]
    # v1 + v2 + v3 metrics all present.
    for key in (
        # v2
        "generative_proceed_rate", "reasoning_execution_rate", "clarify_matrix_consistency",
        # v3 — W-15
        "flowchart_quality_pass_rate",
        "structural_diagram_quality_pass_rate",
        "spatial_diagram_quality_pass_rate",
        "structural_component_grounding_rate",
        "diagram_downgrade_rate",
        "spatial_svg_sanitize_violation_rate",
    ):
        assert key in m, f"snapshot missing {key}"


def test_v3_snapshot_placeholder_values_are_at_or_above_floors():
    """The placeholder snapshot must satisfy every threshold in
    thresholds.json so a fresh clone + ``pytest`` doesn't appear to
    regress.  When a real run replaces the snapshot, these assertions
    either continue to pass (healthy) or fail to flag a regression."""
    snap = json.loads(
        (_REPO_ROOT / "eval" / "snapshots" / "v3-baseline.json").read_text()
    )
    thr = json.loads(
        (_REPO_ROOT / "eval" / "thresholds.json").read_text()
    )
    m = snap["metrics"]
    dq = thr["diagram_quality"]
    assert m["flowchart_quality_pass_rate"] >= dq["flowchart_quality_pass_rate_min"]
    assert m["structural_diagram_quality_pass_rate"] >= dq["structural_diagram_quality_pass_rate_min"]
    assert m["spatial_diagram_quality_pass_rate"] >= dq["spatial_diagram_quality_pass_rate_min"]
    assert m["structural_component_grounding_rate"] >= dq["structural_component_grounding_rate_min"]
    assert m["diagram_downgrade_rate"] <= dq["diagram_downgrade_rate_max"]
    assert m["spatial_svg_sanitize_violation_rate"] <= dq["spatial_svg_sanitize_violation_rate_max"]
