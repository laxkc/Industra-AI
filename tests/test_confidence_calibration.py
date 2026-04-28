"""Phase J — confidence calibration tests.

Verifies that:
  - When all three signals agree at high → final stays high
  - Coverage cap of medium downgrades a high-claimed answer to medium
  - Grounding cap of low downgrades regardless of model + coverage
  - downgrade_reason names the signal that won
  - calibration OFF → claimed band wins (back-compat)
  - shadow grounding (ENABLED but not ENFORCE) doesn't cap
"""
from __future__ import annotations

import pytest

from app.responder.coverage import EvidenceCoverage
from app.responder.grounding import GroundingResult
from app.responder.turn import (
    _build_confidence_metrics,
    _compute_final_confidence,
)


def _coverage(cap: str = "high") -> EvidenceCoverage:
    return EvidenceCoverage(
        strength="strong" if cap == "high" else ("moderate" if cap == "medium" else "weak"),
        top_score=0.04, score_spread=0.01,
        lexical_signal=True, has_required_chunk_types=True,
        reason="test", confidence_cap=cap,
    )


def _grounding(cap: str = "high") -> GroundingResult:
    return GroundingResult(
        grounded=(cap == "high"),
        uncited_claim_count=0,
        invalid_citation_count=0,
        unanchored_number_count=0,
        reason="test",
        confidence_cap=cap,
    )


@pytest.fixture
def calibration_on(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIDENCE_CALIBRATION_ENABLED", True)
    monkeypatch.setattr(cfg, "GROUNDING_VERIFIER_ENFORCE", True)


def test_all_high_stays_high(calibration_on):
    final, reason = _compute_final_confidence(
        claimed="high",
        coverage=_coverage("high"),
        grounding=_grounding("high"),
    )
    assert final == "high"
    # All tied at high; tie-break order picks "model" first.
    assert reason == "model"


def test_coverage_caps_medium(calibration_on):
    final, reason = _compute_final_confidence(
        claimed="high",
        coverage=_coverage("medium"),
        grounding=_grounding("high"),
    )
    assert final == "medium"
    assert reason == "coverage"


def test_grounding_caps_low(calibration_on):
    final, reason = _compute_final_confidence(
        claimed="high",
        coverage=_coverage("high"),
        grounding=_grounding("low"),
    )
    assert final == "low"
    assert reason == "grounding"


def test_model_already_lowest(calibration_on):
    final, reason = _compute_final_confidence(
        claimed="low",
        coverage=_coverage("high"),
        grounding=_grounding("high"),
    )
    assert final == "low"
    assert reason == "model"


def test_calibration_off_uses_claimed(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIDENCE_CALIBRATION_ENABLED", False)
    final, reason = _compute_final_confidence(
        claimed="high",
        coverage=_coverage("low"),
        grounding=_grounding("low"),
    )
    assert final == "high"
    assert reason == "calibration_off"


def test_shadow_grounding_does_not_cap(monkeypatch):
    """GROUNDING_VERIFIER_ENABLED but ENFORCE=False → grounding signal
    is computed + logged, but doesn't affect the final confidence."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "CONFIDENCE_CALIBRATION_ENABLED", True)
    monkeypatch.setattr(cfg, "GROUNDING_VERIFIER_ENABLED", True)
    monkeypatch.setattr(cfg, "GROUNDING_VERIFIER_ENFORCE", False)

    final, reason = _compute_final_confidence(
        claimed="high",
        coverage=_coverage("high"),
        grounding=_grounding("low"),  # would cap to low if enforced
    )
    # Shadow → grounding doesn't apply; final stays at high.
    assert final == "high"
    assert reason != "grounding"


def test_unknown_band_normalises_to_medium(calibration_on):
    """Defensive: a typo'd band coerces to medium."""
    final, reason = _compute_final_confidence(
        claimed="HIGH-CONFIDENT",  # garbage
        coverage=_coverage("high"),
        grounding=_grounding("high"),
    )
    assert final == "medium"


def test_metrics_payload_shape(calibration_on):
    metrics = _build_confidence_metrics(
        claimed="medium",
        coverage=_coverage("medium"),
        grounding=_grounding("high"),
        downgrade_reason="coverage",
    )
    expected = {
        "claimed", "coverage_cap", "grounding_cap", "final",
        "downgrade_reason", "calibration_active", "grounding_enforced",
    }
    assert set(metrics.keys()) == expected
    assert metrics["downgrade_reason"] == "coverage"
    assert metrics["calibration_active"] is True
