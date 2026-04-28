"""Phase C — V2 evidence packer (relevance-gated + chunk-capped).

Behaviour expected when ``EVIDENCE_PACKER_V2=1``:
  - Top-3 always included (regardless of threshold)
  - Pass 2 hits dropped when ``rrf_score < EVIDENCE_RELATIVE_THRESHOLD * top_score``
  - Hard cap at ``EVIDENCE_MAX_CHUNKS`` total
  - ``dropped_below_threshold`` counter populated
  - ``score_threshold_applied`` populated for telemetry
"""
from __future__ import annotations

import pytest

from app.responder import EvidencePack, _render_evidence
from app.retrieval import RetrievalResult


def _hit(chunk_id: str, score: float, page: int = 1) -> RetrievalResult:
    return RetrievalResult(
        chunk_id=chunk_id,
        chunk_type="text",
        page_number=page,
        section_heading="Test",
        text=f"chunk {chunk_id} content",
        image_path=None,
        rrf_score=score,
        semantic_rank=None,
        lexical_rank=None,
    )


@pytest.fixture
def v2_enabled(monkeypatch):
    """Suite-wide opt-in to V2 packer with default thresholds."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "EVIDENCE_PACKER_V2", True)
    monkeypatch.setattr(cfg, "EVIDENCE_RELATIVE_THRESHOLD", 0.5)
    monkeypatch.setattr(cfg, "EVIDENCE_MAX_CHUNKS", 6)


def test_v2_empty_hits_returns_empty_pack(v2_enabled):
    pack = _render_evidence([])
    assert isinstance(pack, EvidencePack)
    assert pack.block == ""
    assert pack.included_count == 0
    assert pack.dropped_below_threshold == 0


def test_v2_top_3_always_included_even_below_threshold(v2_enabled):
    """Top-3 must land regardless of threshold — they're the strongest
    signals retrieval has, never drop them."""
    hits = [
        _hit("a", 0.030),  # top
        _hit("b", 0.005),  # below 0.5*top=0.015 but still in top-3
        _hit("c", 0.001),  # way below threshold but still in top-3
    ]
    pack = _render_evidence(hits)
    assert pack.included_count == 3
    assert pack.dropped_below_threshold == 0
    assert pack.top_score == pytest.approx(0.030)


def test_v2_pass_2_drops_below_threshold(v2_enabled):
    """Pass-2 candidates with score < 0.5*top_score get dropped."""
    hits = [
        _hit("a", 0.030),  # top — Pass 1
        _hit("b", 0.025),  # Pass 1 (top-3)
        _hit("c", 0.020),  # Pass 1 (top-3)
        _hit("d", 0.018),  # Pass 2: above threshold (0.015), kept
        _hit("e", 0.014),  # Pass 2: below threshold, dropped
        _hit("f", 0.005),  # Pass 2: below threshold, dropped
    ]
    pack = _render_evidence(hits)
    assert pack.included_count == 4   # 3 (top-3) + 1 (above threshold)
    assert pack.dropped_below_threshold == 2
    assert pack.score_threshold_applied == pytest.approx(0.015)


def test_v2_hard_cap_at_max_chunks(v2_enabled):
    """When many hits are above threshold, packer stops at max_chunks (6)."""
    hits = [_hit(f"h{i}", 0.030 - i * 0.001) for i in range(10)]
    # All scores 0.030 down to 0.021 — all above threshold (0.015).
    pack = _render_evidence(hits)
    assert pack.included_count == 6   # capped
    assert pack.dropped_below_threshold == 0
    # The hits beyond the cap aren't counted as below-threshold drops;
    # they're just not reached.


def test_v2_top_score_and_threshold_in_pack(v2_enabled):
    """Telemetry fields are populated."""
    hits = [_hit("a", 0.040), _hit("b", 0.020), _hit("c", 0.010)]
    pack = _render_evidence(hits)
    assert pack.top_score == pytest.approx(0.040)
    assert pack.score_threshold_applied == pytest.approx(0.020)


def test_v2_included_chunks_field_populated(v2_enabled):
    """V2 (and V1) populate included_chunks for grounding/coverage use."""
    hits = [_hit("a", 0.030), _hit("b", 0.025)]
    pack = _render_evidence(hits)
    assert len(pack.included_chunks) == 2
    assert pack.included_chunks[0].chunk_id == "a"
    assert pack.included_chunks[1].chunk_id == "b"


def test_v1_path_still_includes_all_when_flag_off(monkeypatch):
    """Default behaviour (V2 off) keeps the legacy include-everything-
    that-fits semantics — protects existing snapshot tests."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "EVIDENCE_PACKER_V2", False)
    hits = [_hit(f"h{i}", 0.030 - i * 0.001) for i in range(10)]
    pack = _render_evidence(hits)
    assert pack.included_count == 10  # all 10 fit
    assert pack.dropped_below_threshold == 0  # V1 doesn't gate by threshold
