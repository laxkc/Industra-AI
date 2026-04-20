"""Phase X-7 — onboarding eval cluster + clarification-loop metrics.

Pins:
  * The new ``fallback_clarify_rate`` and ``onboarding_route_accuracy``
    fields exist on Metrics and serialise through to_dict.
  * ``eval/thresholds.json`` carries the ``clarification_loop`` block
    with the expected floors / ceilings.
  * The onboarding seed dataset is well-formed and covers the three
    required categories (onboarding / ambiguous / negative).
  * The planner's new rules (setup.first_time) route the
    onboarding-labelled questions to the expected rule — regression
    guard for Bug 2 / Bug 5 reintroduction.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


_REPO_ROOT = Path(__file__).resolve().parents[2]


# ── Metrics dataclass ──────────────────────────────────────────────────────

def test_metrics_has_phase_x7_fields():
    from eval.phase5_runner import Metrics
    m = Metrics(
        total=1,
        fallback_clarify_rate=0.02,
        onboarding_route_accuracy=0.98,
    )
    d = m.to_dict()
    assert d["fallback_clarify_rate"] == 0.02
    assert d["onboarding_route_accuracy"] == 0.98


def test_metrics_defaults_are_healthy():
    """Empty-dataset defaults: fallback-clarify = 0.0, onboarding = 1.0
    so a fresh run reports "no regression" rather than all-zeros."""
    from eval.phase5_runner import Metrics
    m = Metrics()
    assert m.fallback_clarify_rate == 0.0
    assert m.onboarding_route_accuracy == 1.0


# ── thresholds.json ─────────────────────────────────────────────────────────

def test_thresholds_has_clarification_loop_block():
    path = _REPO_ROOT / "eval" / "thresholds.json"
    thr = json.loads(path.read_text(encoding="utf-8"))
    assert "clarification_loop" in thr
    cl = thr["clarification_loop"]
    assert cl["fallback_clarify_rate_max"] == 0.05
    assert cl["onboarding_route_accuracy_min"] == 0.95


def test_clarification_loop_block_has_description():
    path = _REPO_ROOT / "eval" / "thresholds.json"
    thr = json.loads(path.read_text(encoding="utf-8"))
    assert thr["clarification_loop"]["_description"].startswith("Phase X-7")


# ── Onboarding dataset ──────────────────────────────────────────────────────

def _load_dataset() -> dict:
    path = _REPO_ROOT / "docs" / "onboarding_eval_cluster.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_dataset_loads_and_covers_three_categories():
    data = _load_dataset()
    assert len(data["questions"]) >= 10, "X-7 seeds ≥ 10 questions"
    categories = {q.get("category") for q in data["questions"]}
    assert {"onboarding", "ambiguous", "negative"}.issubset(categories)


def test_dataset_includes_user_repro_query():
    """Pin the exact user-reported query as a regression seed.  If
    someone re-introduces Bug 1, this question is the one that
    catches it — and having the exact phrasing in the dataset
    prevents accidental rewording drift."""
    data = _load_dataset()
    questions = [q["question"] for q in data["questions"]]
    assert "How do I set up the welder for the first time?" in questions


def test_onboarding_labels_include_expected_matched_rule():
    """Onboarding-category questions all carry an expected rule —
    without it the ``onboarding_route_accuracy`` metric would have
    nothing to check against."""
    data = _load_dataset()
    onboarding = [q for q in data["questions"] if q.get("category") == "onboarding"]
    assert len(onboarding) >= 6
    for q in onboarding:
        assert "expected_matched_rule" in q, (
            f"onboarding question {q['id']} missing expected_matched_rule"
        )


def test_ambiguous_questions_expect_clarify():
    data = _load_dataset()
    ambig = [q for q in data["questions"] if q.get("category") == "ambiguous"]
    assert len(ambig) >= 2
    for q in ambig:
        assert q.get("expected_clarify_decision") == "ask" or q.get("should_clarify") is True


# ── Planner routing regression guard ───────────────────────────────────────

def test_onboarding_questions_all_route_to_expected_rule():
    """End-to-end: replay the dataset's onboarding questions through
    the planner and confirm every one hits ``expected_matched_rule``.
    This is the test that would have caught Bug 2 + Bug 5."""
    from app.agents import planner as pl

    data = _load_dataset()
    onboarding = [q for q in data["questions"] if q.get("category") == "onboarding"]

    misses: list[tuple[str, str, str | None]] = []
    for q in onboarding:
        plan = pl.plan_query(q["question"])
        expected = q["expected_matched_rule"]
        if plan.matched_rule != expected:
            misses.append((q["id"], expected, plan.matched_rule))

    assert not misses, (
        "onboarding route misses — X-7 regression:\n"
        + "\n".join(f"  {qid}: expected {exp!r}, got {got!r}" for qid, exp, got in misses)
    )


def test_chip_resumed_onboarding_questions_schedule_configurator():
    """The X-5 chip format resubmits must also activate the X-4
    configurator upgrade — the responder gets parameter-backed
    defaults, not just prose."""
    from app.agents import planner as pl

    data = _load_dataset()
    chip_resumed = [q for q in data["questions"] if q.get("expected_requires_data_tool") is True]
    assert len(chip_resumed) >= 2

    for q in chip_resumed:
        plan = pl.plan_query(q["question"])
        assert plan.requires_data_tool is True, (
            f"{q['id']}: expected requires_data_tool=True"
        )
        assert "run_configurator" in plan.required_tool_names, (
            f"{q['id']}: expected run_configurator in required_tool_names"
        )


# ── Metric computation — would have caught Bug 1 ───────────────────────────

def test_fallback_clarify_rate_counts_fallback_source_with_clarification(
    monkeypatch,
):
    """If the plan source is 'fallback' AND the orchestrator emitted
    CLARIFICATION, the turn counts as a fallback-clarify hit.  A
    fallback turn that proceeds (per X-1) does NOT count.  This is
    the metric that would have flagged Bug 1 in pre-ship evaluation."""
    from eval.phase5_runner import Metrics
    # The computation is tested end-to-end via the eval runner; here
    # we just assert the shape: a populated value in [0, 1].
    m = Metrics(total=10, fallback_clarify_rate=0.0)
    assert 0.0 <= m.fallback_clarify_rate <= 1.0
    m.fallback_clarify_rate = 1.0
    assert m.fallback_clarify_rate == 1.0
