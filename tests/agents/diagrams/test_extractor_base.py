"""Phase Z-0a — extractor base + combiner tests.

Pin the confidence math so later kind-specific extractors can rely
on it:

  * pattern hit alone clears the 0.7 min_spec_confidence bar;
  * keyword hit alone lands in the [0.4, 0.7) degraded band;
  * anchor hit alone lands under 0.5;
  * two layers agreeing gets +0.10, capped at 1.0;
  * overall confidence is the weakest-link min over required keys;
  * a value without a grounding ref is combinable but an anchor
    ref takes precedence when present.
"""

from __future__ import annotations

import pytest

from app.agents._extractors import (
    AGREEMENT_BONUS,
    ANCHOR_CONFIDENCE,
    CONFIDENCE_CAP,
    ExtractedField,
    GroundingRef,
    KEYWORD_CONFIDENCE,
    PATTERN_CONFIDENCE,
    combine_extractions,
    overall_confidence,
)


# ── Constants sanity ────────────────────────────────────────────────────────

def test_confidence_constants_form_a_descending_ladder():
    """Precision beats keyword beats anchor — a later phase that
    quietly flips this ordering would silently break downstream
    thresholds."""
    assert PATTERN_CONFIDENCE > KEYWORD_CONFIDENCE > ANCHOR_CONFIDENCE
    assert PATTERN_CONFIDENCE >= 0.7      # clears min_spec_confidence alone
    assert KEYWORD_CONFIDENCE < 0.7       # degraded band alone
    assert ANCHOR_CONFIDENCE < 0.5        # requires agreement to clear


def test_agreement_bonus_is_additive_and_capped():
    assert AGREEMENT_BONUS > 0
    assert KEYWORD_CONFIDENCE + AGREEMENT_BONUS <= CONFIDENCE_CAP
    assert PATTERN_CONFIDENCE + AGREEMENT_BONUS <= CONFIDENCE_CAP


# ── GroundingRef ────────────────────────────────────────────────────────────

def test_grounding_ref_is_anchored_only_when_chunk_or_tool_present():
    assert GroundingRef(page=7).is_anchored is False
    assert GroundingRef(page=7, chunk_id="c1").is_anchored is True
    assert GroundingRef(tool="lookup_polarity").is_anchored is True
    assert GroundingRef().is_anchored is False


def test_grounding_ref_round_trips_via_model_dump():
    """GroundingRef moved to a Pydantic model in Z-1 so the spec
    layer has a single source of truth; the dataclass ``to_dict``
    is gone, ``model_dump`` is the canonical serialiser."""
    ref = GroundingRef(page=3, section="Specs", chunk_id="c1", tool="lookup_polarity")
    assert ref.model_dump() == {
        "page": 3, "section": "Specs", "chunk_id": "c1", "tool": "lookup_polarity",
    }


# ── Single-layer extractions ────────────────────────────────────────────────

def test_pattern_alone_produces_high_confidence():
    f = ExtractedField(
        key="polarity", value="DCEP", layer="pattern",
        confidence=PATTERN_CONFIDENCE,
        grounding_ref=GroundingRef(page=7, chunk_id="c1"),
    )
    combined = combine_extractions([f])
    assert combined["polarity"].confidence == PATTERN_CONFIDENCE
    assert combined["polarity"].agreed_on is False
    assert combined["polarity"].layers == ["pattern"]


def test_keyword_alone_lands_in_degraded_band():
    f = ExtractedField(
        key="direction", value="push", layer="keyword",
        confidence=KEYWORD_CONFIDENCE,
        grounding_ref=GroundingRef(page=12, chunk_id="c2"),
    )
    combined = combine_extractions([f])
    # 0.4 ≤ 0.7 < 0.7  → responder will render with degraded badge.
    assert 0.4 <= combined["direction"].confidence < 0.7


def test_anchor_alone_lands_below_render_threshold():
    f = ExtractedField(
        key="motion", value="weave", layer="anchor",
        confidence=ANCHOR_CONFIDENCE,
        grounding_ref=GroundingRef(chunk_id="c3"),
    )
    combined = combine_extractions([f])
    assert combined["motion"].confidence < 0.5


# ── Agreement bonus ────────────────────────────────────────────────────────

def test_two_layers_agreeing_adds_agreement_bonus():
    pat = ExtractedField(
        key="polarity", value="DCEP", layer="pattern",
        confidence=PATTERN_CONFIDENCE,
        grounding_ref=GroundingRef(chunk_id="c1"),
    )
    kwd = ExtractedField(
        key="polarity", value="DCEP", layer="keyword",
        confidence=KEYWORD_CONFIDENCE,
        grounding_ref=None,
    )
    combined = combine_extractions([pat, kwd])
    cf = combined["polarity"]
    assert cf.agreed_on is True
    # Bonus lifts the higher layer (pattern) by +0.10.
    assert cf.confidence == pytest.approx(
        min(PATTERN_CONFIDENCE + AGREEMENT_BONUS, CONFIDENCE_CAP)
    )
    assert set(cf.layers) == {"pattern", "keyword"}


def test_keyword_plus_anchor_agreement_clears_render_threshold():
    """Keyword alone is 0.70; agreement with anchor lifts it to 0.80
    — the "two weak signals agree" case that we want to render."""
    kwd = ExtractedField(
        key="direction", value="push", layer="keyword",
        confidence=KEYWORD_CONFIDENCE, grounding_ref=None,
    )
    anc = ExtractedField(
        key="direction", value="push", layer="anchor",
        confidence=ANCHOR_CONFIDENCE,
        grounding_ref=GroundingRef(chunk_id="c9"),
    )
    combined = combine_extractions([kwd, anc])
    cf = combined["direction"]
    assert cf.agreed_on is True
    assert cf.confidence >= 0.7


def test_bonus_does_not_exceed_cap():
    """Two pattern hits on the same value: 0.90 + 0.10 = 1.00, cap."""
    a = ExtractedField(
        key="polarity", value="DCEP", layer="pattern",
        confidence=PATTERN_CONFIDENCE, grounding_ref=GroundingRef(chunk_id="c1"),
    )
    b = ExtractedField(
        key="polarity", value="DCEP", layer="pattern",
        confidence=PATTERN_CONFIDENCE, grounding_ref=GroundingRef(chunk_id="c2"),
    )
    cf = combine_extractions([a, b])["polarity"]
    assert cf.confidence <= CONFIDENCE_CAP


# ── Grounding-ref resolution ───────────────────────────────────────────────

def test_anchor_ref_wins_over_pattern_ref():
    """Anchor provides the richest ref (it's the layer that *has* to
    find the value in evidence), so combiner prefers it."""
    pat = ExtractedField(
        key="polarity", value="DCEP", layer="pattern",
        confidence=PATTERN_CONFIDENCE,
        grounding_ref=GroundingRef(page=7),  # synthetic, unanchored
    )
    anc = ExtractedField(
        key="polarity", value="DCEP", layer="anchor",
        confidence=ANCHOR_CONFIDENCE,
        grounding_ref=GroundingRef(page=7, section="Specs", chunk_id="c1"),
    )
    cf = combine_extractions([pat, anc])["polarity"]
    assert cf.grounding_ref is not None
    assert cf.grounding_ref.chunk_id == "c1"
    assert cf.grounding_ref.section == "Specs"


def test_falls_back_to_any_ref_when_anchor_absent():
    pat = ExtractedField(
        key="polarity", value="DCEP", layer="pattern",
        confidence=PATTERN_CONFIDENCE,
        grounding_ref=GroundingRef(page=7, chunk_id="c1"),
    )
    combined = combine_extractions([pat])
    assert combined["polarity"].grounding_ref.chunk_id == "c1"


# ── Conflict resolution ────────────────────────────────────────────────────

def test_higher_confidence_group_wins_over_lower():
    """Pattern says 'DCEP', keyword says 'DCEN' — pattern wins on
    confidence, no agreement bonus."""
    pat = ExtractedField(
        key="polarity", value="DCEP", layer="pattern",
        confidence=PATTERN_CONFIDENCE,
        grounding_ref=GroundingRef(chunk_id="c1"),
    )
    kwd = ExtractedField(
        key="polarity", value="DCEN", layer="keyword",
        confidence=KEYWORD_CONFIDENCE, grounding_ref=None,
    )
    cf = combine_extractions([pat, kwd])["polarity"]
    assert cf.value == "DCEP"
    assert cf.agreed_on is False
    assert cf.confidence == PATTERN_CONFIDENCE


# ── Overall confidence (weakest link) ──────────────────────────────────────

def test_overall_confidence_is_min_over_required_keys():
    combined = combine_extractions([
        ExtractedField("a", 1, "pattern", PATTERN_CONFIDENCE,
                       GroundingRef(chunk_id="c1")),
        ExtractedField("b", 2, "keyword", KEYWORD_CONFIDENCE, None),
        ExtractedField("c", 3, "anchor",  ANCHOR_CONFIDENCE,
                       GroundingRef(chunk_id="c2")),
    ])
    # Required: a + b + c → min(0.90, 0.70, 0.50) = 0.50.
    assert overall_confidence(combined, required_keys=["a", "b", "c"]) == pytest.approx(
        ANCHOR_CONFIDENCE
    )
    # Required: a + b only → min(0.90, 0.70) = 0.70.
    assert overall_confidence(combined, required_keys=["a", "b"]) == pytest.approx(
        KEYWORD_CONFIDENCE
    )


def test_missing_required_key_scores_overall_zero():
    """This is how "missing socket tanks the diagram" is expressed."""
    combined = combine_extractions([
        ExtractedField("a", 1, "pattern", PATTERN_CONFIDENCE,
                       GroundingRef(chunk_id="c1")),
    ])
    # b is required but absent → weakest link is 0.0.
    assert overall_confidence(combined, required_keys=["a", "b"]) == 0.0


def test_overall_confidence_empty_required_returns_zero():
    combined = combine_extractions([])
    assert overall_confidence(combined, required_keys=[]) == 0.0


# ── Hashable projection (dict / list values) ───────────────────────────────

def test_combiner_handles_dict_valued_fields():
    """A connection edge is a dict {from_id, to_id, label}; the
    combiner must group by *value* without crashing on unhashable
    types."""
    a = ExtractedField(
        key="edge",
        value={"from": "torch", "to": "machine", "label": "electrode"},
        layer="pattern", confidence=PATTERN_CONFIDENCE,
        grounding_ref=GroundingRef(chunk_id="c1"),
    )
    b = ExtractedField(
        key="edge",
        value={"from": "torch", "to": "machine", "label": "electrode"},
        layer="keyword", confidence=KEYWORD_CONFIDENCE,
        grounding_ref=None,
    )
    cf = combine_extractions([a, b])["edge"]
    assert cf.agreed_on is True
    assert cf.value == {"from": "torch", "to": "machine", "label": "electrode"}


# ── ExtractedField / CombinedField serialisation ───────────────────────────

def test_extracted_field_to_dict_is_stable():
    f = ExtractedField(
        key="polarity", value="DCEP", layer="pattern",
        confidence=0.9123456,
        grounding_ref=GroundingRef(chunk_id="c1", page=7),
    )
    d = f.to_dict()
    assert d["key"] == "polarity"
    assert d["value"] == "DCEP"
    assert d["layer"] == "pattern"
    assert d["confidence"] == 0.9123   # rounded to 4dp
    assert d["grounding_ref"]["chunk_id"] == "c1"


def test_combined_field_to_dict_is_stable():
    cf = combine_extractions([
        ExtractedField("k", "v", "pattern", PATTERN_CONFIDENCE,
                       GroundingRef(chunk_id="c1")),
    ])["k"]
    d = cf.to_dict()
    assert d["key"] == "k"
    assert d["value"] == "v"
    assert d["agreed_on"] is False
    assert d["layers"] == ["pattern"]
    assert d["grounding_ref"]["chunk_id"] == "c1"
