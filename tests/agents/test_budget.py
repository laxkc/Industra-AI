"""Tests for app.agents._budget."""

from __future__ import annotations

import time

import pytest

from app.agents import _budget


def test_fast_stage_not_degraded():
    report = _budget.BudgetReport()
    with _budget.stage(report, "router") as sw:
        pass
    assert not sw.degraded
    assert report.stages[0].name == "router"
    assert report.stages[0].elapsed_ms >= 0


def test_slow_stage_marks_degraded():
    report = _budget.BudgetReport()
    with _budget.stage(report, "retrieval", budget_ms=1, degrade_factor=1.5) as sw:
        time.sleep(0.01)
    assert sw.degraded
    assert "retrieval" in report.degraded_stages()


def test_elapsed_ms_captured():
    report = _budget.BudgetReport()
    with _budget.stage(report, "responder_full", budget_ms=1000) as sw:
        time.sleep(0.02)
    assert sw.elapsed_ms >= 15


def test_total_elapsed_sums_stages():
    report = _budget.BudgetReport()
    with _budget.stage(report, "router"):
        pass
    with _budget.stage(report, "planner"):
        pass
    assert report.total_elapsed_ms == sum(s.elapsed_ms for s in report.stages)


def test_exception_does_not_mask():
    report = _budget.BudgetReport()
    with pytest.raises(RuntimeError, match="kaboom"):
        with _budget.stage(report, "planner"):
            raise RuntimeError("kaboom")
    # Stage is still recorded even when the wrapped block raises.
    assert any(s.name == "planner" for s in report.stages)


def test_default_budget_from_table():
    report = _budget.BudgetReport()
    with _budget.stage(report, "verifier"):
        pass
    assert report.stages[0].budget_ms == _budget.STAGE_BUDGETS_MS["verifier"]


def test_unknown_stage_gets_default_budget():
    report = _budget.BudgetReport()
    with _budget.stage(report, "zzz_unknown"):
        pass
    assert report.stages[0].budget_ms == 300  # fallback in stage()


def test_report_to_dict_shape():
    report = _budget.BudgetReport()
    with _budget.stage(report, "router", budget_ms=5):
        pass
    d = report.to_dict()
    assert "stages" in d and "total_elapsed_ms" in d and "degraded_stages" in d
    assert d["stages"][0]["name"] == "router"
    assert isinstance(d["total_elapsed_ms"], int)


def test_over_by_ms_when_degraded():
    report = _budget.BudgetReport()
    with _budget.stage(report, "retrieval", budget_ms=1, degrade_factor=1.5) as sw:
        time.sleep(0.01)
    assert sw.over_by_ms > 0
