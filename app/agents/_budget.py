"""
Latency budget tracker + degradation policy (§9 of the refactor plan).

Each orchestrator stage declares a soft budget in milliseconds.  Actual
duration is measured with ``time.monotonic()``.  When a stage exceeds
``budget_ms * DEGRADE_FACTOR`` the budget tracker raises a
:class:`DegradeSignal` that the Orchestrator can consult to decide how
to proceed (skip rerank, drop the Verifier, downgrade confidence, …).

Design notes
------------
* No coroutines / threads required.  The tracker is a synchronous
  stopwatch you start/stop around each stage.
* The decision ("should we strip this stage?") is kept out of the
  tracker — we expose signals, the Orchestrator owns the policy.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


# ── Standard stage budgets (ms) — see refactor plan §9.1 ────────────────────

STAGE_BUDGETS_MS: dict[str, int] = {
    "router":      5,
    "planner":   300,
    "retrieval": 400,
    "context":    50,
    "reasoning": 400,
    "responder_first_token": 400,
    "responder_full":        600,
    "verifier":  300,
    "artifact":  200,
}


@dataclass
class StageMeasurement:
    name: str
    budget_ms: int
    elapsed_ms: int = 0
    degraded: bool = False

    def to_dict(self) -> dict:
        return {
            "name":       self.name,
            "budget_ms":  self.budget_ms,
            "elapsed_ms": self.elapsed_ms,
            "degraded":   self.degraded,
        }


@dataclass
class BudgetReport:
    stages: list[StageMeasurement] = field(default_factory=list)
    total_elapsed_ms: int = 0

    def add(self, m: StageMeasurement) -> None:
        self.stages.append(m)
        self.total_elapsed_ms += m.elapsed_ms

    def degraded_stages(self) -> list[str]:
        return [m.name for m in self.stages if m.degraded]

    def to_dict(self) -> dict:
        return {
            "stages":           [s.to_dict() for s in self.stages],
            "total_elapsed_ms": self.total_elapsed_ms,
            "degraded_stages":  self.degraded_stages(),
        }


# ── Stopwatch ───────────────────────────────────────────────────────────────

class Stopwatch:
    """Context-manager stopwatch that records a :class:`StageMeasurement`.

    Usage::

        report = BudgetReport()
        with stage(report, "planner") as sw:
            plan = planner.plan_query(q)
        if sw.degraded:
            logger.warning("planner over budget by %dms", sw.over_by_ms)
    """

    def __init__(self, report: BudgetReport, name: str, budget_ms: int, degrade_factor: float) -> None:
        self._report = report
        self._name = name
        self._budget_ms = max(1, int(budget_ms))
        self._degrade_factor = max(1.0, float(degrade_factor))
        self._t0: float = 0.0
        self._m: StageMeasurement | None = None

    # Public properties (readable after context exit).
    @property
    def degraded(self) -> bool:
        return bool(self._m and self._m.degraded)

    @property
    def elapsed_ms(self) -> int:
        return int(self._m.elapsed_ms) if self._m else 0

    @property
    def over_by_ms(self) -> int:
        if not self._m:
            return 0
        return max(0, self._m.elapsed_ms - self._budget_ms)

    # Context-manager hooks.
    def __enter__(self) -> "Stopwatch":
        self._t0 = time.monotonic()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        elapsed_ms = int((time.monotonic() - self._t0) * 1000)
        threshold = int(self._budget_ms * self._degrade_factor)
        self._m = StageMeasurement(
            name=self._name, budget_ms=self._budget_ms,
            elapsed_ms=elapsed_ms, degraded=(elapsed_ms > threshold),
        )
        self._report.add(self._m)
        if self._m.degraded:
            logger.info(
                "stage %s degraded: elapsed=%dms > threshold=%dms (budget=%dms * %.2f)",
                self._name, elapsed_ms, threshold, self._budget_ms, self._degrade_factor,
            )
        return False  # never suppress exceptions


def stage(report: BudgetReport, name: str, budget_ms: int | None = None,
          degrade_factor: float | None = None) -> Stopwatch:
    """Start a stopwatch for the named stage.

    If ``budget_ms`` or ``degrade_factor`` are omitted, defaults from
    :data:`STAGE_BUDGETS_MS` and :data:`app.config.DEGRADE_FACTOR` are used.
    """
    from app import config as _cfg
    budget = STAGE_BUDGETS_MS.get(name, 300) if budget_ms is None else int(budget_ms)
    factor = _cfg.DEGRADE_FACTOR if degrade_factor is None else float(degrade_factor)
    return Stopwatch(report, name, budget, factor)
