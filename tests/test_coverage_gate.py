"""Phase H — coverage gate tests.

Verifies that:
  - assess_coverage returns the right strength for each threshold band
  - 'absent' fires on no hits
  - 'weak' fires on too-few hits even when scores are OK
  - 'strong' requires lexical signal AND (for artifact intents) the right
    chunk types — falls back to moderate when either is missing
  - confidence_cap maps consistently to strength
  - the event payload shape is flat + sortable for the frontend banner
"""
from __future__ import annotations

import pytest

from app.responder import EvidenceCoverage, assess_coverage
from app.retrieval import RetrievalResult


def _hit(
    chunk_id: str = "x",
    score: float = 0.030,
    chunk_type: str = "text",
    lexical_rank: int | None = None,
    page: int = 1,
) -> RetrievalResult:
    return RetrievalResult(
        chunk_id=chunk_id,
        chunk_type=chunk_type,
        page_number=page,
        section_heading="Test",
        text="content",
        image_path=None,
        rrf_score=score,
        semantic_rank=1,
        lexical_rank=lexical_rank,
    )


def test_no_hits_yields_absent():
    cov = assess_coverage([], "question")
    assert isinstance(cov, EvidenceCoverage)
    assert cov.strength == "absent"
    assert cov.confidence_cap == "low"
    assert cov.top_score == 0.0
    assert cov.reason == "no_hits"


def test_one_hit_yields_weak():
    """Single hit is too thin to triangulate, even at high score."""
    cov = assess_coverage([_hit(score=0.040)], "question")
    assert cov.strength == "weak"


def test_strong_requires_lexical_signal():
    """High top score but no lexical top-5 hit → moderate, not strong."""
    hits = [
        _hit("a", score=0.040, lexical_rank=None),
        _hit("b", score=0.025, lexical_rank=None),
    ]
    cov = assess_coverage(hits, "question")
    assert cov.strength == "moderate"
    assert "no_lexical_top5" in cov.reason


def test_strong_with_lexical_signal():
    hits = [
        _hit("a", score=0.040, lexical_rank=1),
        _hit("b", score=0.025, lexical_rank=3),
    ]
    cov = assess_coverage(hits, "question")
    assert cov.strength == "strong"
    assert cov.confidence_cap == "high"
    assert cov.lexical_signal is True


def test_moderate_band():
    hits = [
        _hit("a", score=0.025, lexical_rank=2),
        _hit("b", score=0.018, lexical_rank=4),
    ]
    cov = assess_coverage(hits, "question")
    assert cov.strength == "moderate"
    assert cov.confidence_cap == "medium"


def test_weak_band():
    hits = [
        _hit("a", score=0.014, lexical_rank=2),
        _hit("b", score=0.011, lexical_rank=3),
    ]
    cov = assess_coverage(hits, "question")
    assert cov.strength == "weak"
    assert cov.confidence_cap == "low"


def test_diagram_intent_requires_figure_or_table_for_strong():
    """Artifact intent: strong score without required chunk types →
    moderate, not strong.  Mirrors Phase C reroute's chunk_type check."""
    hits = [
        _hit("a", score=0.040, chunk_type="text", lexical_rank=1),
        _hit("b", score=0.030, chunk_type="text", lexical_rank=2),
    ]
    cov = assess_coverage(hits, "diagram")
    assert cov.strength == "moderate"
    assert "missing_required_chunk_types" in cov.reason


def test_diagram_intent_strong_with_figure():
    hits = [
        _hit("a", score=0.040, chunk_type="figure", lexical_rank=1),
        _hit("b", score=0.030, chunk_type="text",   lexical_rank=2),
    ]
    cov = assess_coverage(hits, "diagram")
    assert cov.strength == "strong"
    assert cov.has_required_chunk_types is True


def test_event_payload_shape():
    """The frontend banner reads a flat dict — assert the keys."""
    hits = [_hit("a", score=0.040, lexical_rank=1), _hit("b", score=0.020)]
    cov = assess_coverage(hits, "question")
    payload = cov.as_event_payload()
    assert set(payload.keys()) == {"strength", "top_score", "score_spread", "reason"}
    assert isinstance(payload["top_score"], float)
    assert payload["top_score"] == pytest.approx(0.040, abs=1e-4)
