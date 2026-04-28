"""Phase H — coverage gate (pre-Claude, heuristic, no LLM).

Inspects retrieval quality BEFORE the expensive Claude call and stamps
the turn with a ``strength`` label.  Two consumers:

  - The ``evidence`` SSE event carries the coverage object so the frontend
    can surface a "weak signal" banner without needing telemetry hooks.
  - Phase J reads ``confidence_cap`` when computing final confidence,
    so a strong-claimed answer on weak evidence gets honestly downgraded.

Strength rubric (calibrated against observed RRF scores):
    absent    : no hits OR top_score < weak_threshold
    weak      : top_score in [weak, moderate)  OR  fewer than 2 hits in top-10
    moderate  : top_score in [moderate, strong)
    strong    : top_score >= strong AND lexical_signal
                AND (artifact intent → has_required_chunk_types)

The thresholds are env-tunable so a different corpus / model can shift
them without code changes.  Default values come from observed data on
the OmniPro 220 manual: a "good" retrieval typically peaks at 0.025–0.040;
weak retrievals (vocabulary mismatch) peak at 0.008–0.015.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app import config as _cfg
from app.retrieval import RetrievalResult

from .intent import _ARTIFACT_INTENT_REQUIRED_CHUNK_TYPES


CoverageStrength = Literal["strong", "moderate", "weak", "absent"]

# Mapping from strength → confidence band cap.  Phase J consumes this.
_STRENGTH_TO_CONFIDENCE_CAP: dict[CoverageStrength, str] = {
    "strong":   "high",
    "moderate": "medium",
    "weak":     "low",
    "absent":   "low",
}


@dataclass
class EvidenceCoverage:
    strength:                 CoverageStrength
    top_score:                float
    score_spread:             float
    lexical_signal:           bool
    has_required_chunk_types: bool
    reason:                   str
    confidence_cap:           str

    def as_event_payload(self) -> dict:
        """Shape used in the ``evidence`` SSE event for frontend
        consumption.  Tight + flat — easy for a banner to read."""
        return {
            "strength":       self.strength,
            "top_score":      round(self.top_score, 4),
            "score_spread":   round(self.score_spread, 4),
            "reason":         self.reason,
        }


def _median(xs: list[float]) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return (s[mid - 1] + s[mid]) / 2.0


def assess_coverage(
    hits: list[RetrievalResult],
    intent: str,
) -> EvidenceCoverage:
    """Compute coverage signals from retrieval hits + intent.

    Pure function — no I/O, no Claude.  Safe to call on the hot path
    even when the gate flag is off (the result is just not acted upon)."""
    weak_t = float(_cfg.COVERAGE_WEAK_THRESHOLD)
    moderate_t = float(_cfg.COVERAGE_MODERATE_THRESHOLD)
    strong_t = float(_cfg.COVERAGE_STRONG_THRESHOLD)

    if not hits:
        return EvidenceCoverage(
            strength="absent",
            top_score=0.0,
            score_spread=0.0,
            lexical_signal=False,
            has_required_chunk_types=False,
            reason="no_hits",
            confidence_cap=_STRENGTH_TO_CONFIDENCE_CAP["absent"],
        )

    scores = [float(h.rrf_score) for h in hits]
    top_score = max(scores)
    score_spread = top_score - _median(scores)

    # Did any hit appear in the top-5 of the lexical search?  Strong signal
    # that the question's literal terms match document text — defends
    # against semantic-only hallucinations.
    lexical_signal = any(
        (h.lexical_rank is not None and h.lexical_rank <= 5)
        for h in hits
    )

    # For artifact intents, also check whether the required chunk types
    # actually showed up (this overlaps Phase C reroute but provides an
    # independent signal — reroute changes intent; coverage flags weakness
    # even when the intent stays as-is).
    required = _ARTIFACT_INTENT_REQUIRED_CHUNK_TYPES.get(intent)
    has_required = True
    if required:
        chunk_types_present = {h.chunk_type for h in hits[:10]}
        has_required = bool(chunk_types_present & required)

    # Strength rubric.
    if top_score < weak_t:
        strength: CoverageStrength = "weak" if top_score > 0 else "absent"
        reason = (
            f"top_score {top_score:.4f} < weak_threshold {weak_t:.4f}"
        )
    elif top_score < moderate_t:
        strength = "weak"
        reason = (
            f"top_score {top_score:.4f} in [weak, moderate) "
            f"[{weak_t:.4f}, {moderate_t:.4f})"
        )
    elif top_score < strong_t:
        strength = "moderate"
        reason = (
            f"top_score {top_score:.4f} in [moderate, strong) "
            f"[{moderate_t:.4f}, {strong_t:.4f})"
        )
    else:
        # Top score crosses the strong threshold — but require lexical
        # signal AND (for artifact intents) the right chunk types to
        # actually claim "strong".  Falls back to moderate otherwise.
        if lexical_signal and has_required:
            strength = "strong"
            reason = (
                f"top_score {top_score:.4f} >= strong_threshold "
                f"{strong_t:.4f} with lexical+required-types support"
            )
        else:
            strength = "moderate"
            missing = []
            if not lexical_signal:
                missing.append("no_lexical_top5")
            if not has_required:
                missing.append("missing_required_chunk_types")
            reason = (
                f"top_score {top_score:.4f} >= {strong_t:.4f} but "
                f"downgraded to moderate ({', '.join(missing)})"
            )

    # Two-or-fewer hits is a weak signal regardless of top score —
    # retrieval found basically nothing to triangulate against.
    if len(hits) < 2 and strength != "absent":
        strength = "weak"
        reason = f"only {len(hits)} hit(s) returned — too thin for {intent}"

    return EvidenceCoverage(
        strength=strength,
        top_score=top_score,
        score_spread=score_spread,
        lexical_signal=lexical_signal,
        has_required_chunk_types=has_required,
        reason=reason,
        confidence_cap=_STRENGTH_TO_CONFIDENCE_CAP[strength],
    )
