"""Phase Z-0b — canonical vocabulary tests.

Pin the contract the keyword layer of the extractor stack relies on:

  * every canonical kind is reachable from ≥ 2 synonyms (the
    "vocabulary isn't brittle" invariant);
  * synonyms inside a category are unique — a phrase can't map to
    two kinds;
  * case / whitespace normalisation works as advertised;
  * word-boundary matching prevents sub-word false positives
    ("gunsmith" does not match "gun");
  * overlapping alternatives resolve to the longer phrase first
    ("mig gun" wins over "gun").
"""

from __future__ import annotations

import pytest

from app.agents._extractors import vocabulary as vc


# ── Structural invariants ──────────────────────────────────────────────────

def test_every_canonical_has_multiple_synonyms():
    """If a canonical kind has only one synonym, the keyword layer
    is barely better than a pattern — it's not worth a category
    entry.  The rule is ≥ 2 synonyms per canonical; adding a kind
    with only one synonym is a build-time failure."""
    offenders: list[str] = []
    for cat, table in vc.VOCABULARY.items():
        for canonical, variants in table.items():
            if len(variants) < 2:
                offenders.append(f"{cat}/{canonical} has {len(variants)} synonym(s)")
    assert not offenders, "\n".join(offenders)


def test_synonym_uniqueness_within_category():
    """A synonym must map to exactly one canonical per category —
    ambiguous maps (e.g. 'cable' → two kinds) silently corrupt
    downstream logic."""
    for cat, table in vc.VOCABULARY.items():
        seen: dict[str, str] = {}
        for canonical, variants in table.items():
            for v in variants:
                key = v.lower()
                assert key not in seen, (
                    f"duplicate synonym {v!r} in {cat}: "
                    f"{seen[key]!r} vs {canonical!r}"
                )
                seen[key] = canonical


def test_expected_categories_exist():
    expected = {"component", "polarity", "direction", "motion",
                "socket_role", "process", "material"}
    assert set(vc.categories()) == expected


def test_vocabulary_size_in_expected_range():
    """Total synonym count — keeps the vocabulary from unbounded
    sprawl (and from regressing to brittle-regex size)."""
    total = sum(len(v) for t in vc.VOCABULARY.values() for v in t.values())
    assert 110 <= total <= 180, f"vocabulary has {total} synonyms"


# ── canonical_values / lookup ──────────────────────────────────────────────

def test_canonical_values_for_polarity():
    assert set(vc.canonical_values("polarity")) == {"DCEP", "DCEN", "AC"}


def test_lookup_resolves_case_and_whitespace():
    assert vc.lookup("DCEP", category="polarity") == "DCEP"
    assert vc.lookup("dcep", category="polarity") == "DCEP"
    assert vc.lookup("  dc+ ", category="polarity") == "DCEP"
    assert vc.lookup("Reverse Polarity", category="polarity") == "DCEP"


def test_lookup_misses_return_none():
    assert vc.lookup("not-a-word", category="polarity") is None


def test_lookup_unknown_category_is_a_bug():
    with pytest.raises(KeyError):
        vc.canonical_values("not-a-category")


# ── canonicalize() — the keyword layer's actual entry point ────────────────

def test_canonicalize_single_component_hit():
    hits = vc.canonicalize("Connect the ground clamp to the workpiece.",
                           categories=["component"])
    kinds = [h.canonical for h in hits]
    assert "ground_clamp" in kinds
    assert "workpiece" in kinds


def test_canonicalize_returns_hits_in_text_order():
    text = "Connect the ground clamp to the workpiece."
    hits = vc.canonicalize(text, categories=["component"])
    # ground clamp appears before workpiece in the text.
    assert hits == sorted(hits, key=lambda h: h.start)


def test_canonicalize_captures_synonym_span():
    text = "Route the gas hose from the regulator."
    hits = vc.canonicalize(text, categories=["component"])
    by_kind = {h.canonical: h for h in hits}
    assert by_kind["gas_line"].synonym.lower() == "gas hose"
    # Span must match original text (offsets-correct).
    assert text[by_kind["gas_line"].start : by_kind["gas_line"].end] == "gas hose"


def test_canonicalize_polarity_phrases():
    hits = vc.canonicalize("Use DCEP for MIG on 1/8 inch mild steel.",
                           categories=["polarity", "process", "material"])
    by_cat = {(h.category, h.canonical) for h in hits}
    assert ("polarity", "DCEP") in by_cat
    assert ("process", "MIG") in by_cat
    assert ("material", "mild_steel") in by_cat


def test_canonicalize_direction_cues():
    h = vc.canonicalize("Use forehand technique for thin aluminium.",
                        categories=["direction"])
    assert any(x.canonical == "push" for x in h)


def test_canonicalize_motion_cues():
    h = vc.canonicalize("Run a stringer bead on vertical joints.",
                        categories=["motion"])
    assert any(x.canonical == "stringer" for x in h)


def test_canonicalize_across_all_categories_by_default():
    hits = vc.canonicalize("DCEP on MIG with a stringer bead")
    seen = {h.category for h in hits}
    assert {"polarity", "process", "motion"}.issubset(seen)


# ── Word-boundary guards ───────────────────────────────────────────────────

def test_word_boundary_blocks_subword_match():
    """'gunsmith' must NOT register a 'gun' component hit; a naive
    substring match would false-positive here."""
    hits = vc.canonicalize("The gunsmith calibrated the welder.",
                           categories=["component"])
    # No component match on "gun" (gunsmith); machine may hit on "welder".
    assert not any(h.canonical == "torch" for h in hits)


def test_multi_word_synonym_preferred_over_sub_word():
    """'mig gun' resolves to 'torch', not a 'mig' process + 'gun'
    component split.  Longer alternatives sort first in the regex
    alternation."""
    hits = vc.canonicalize("Clean the mig gun tip before welding.",
                           categories=["component"])
    # Exactly one torch hit spanning 'mig gun', not two overlapping hits.
    torch_hits = [h for h in hits if h.canonical == "torch"]
    assert len(torch_hits) == 1
    assert torch_hits[0].synonym.lower() == "mig gun"


def test_hyphenated_and_spaced_variants_both_match():
    h1 = vc.canonicalize("Use flux-core for dirty steel.", categories=["process"])
    h2 = vc.canonicalize("Use flux core for dirty steel.", categories=["process"])
    assert [x.canonical for x in h1] == ["Flux-core"]
    assert [x.canonical for x in h2] == ["Flux-core"]


# ── Negative coverage ─────────────────────────────────────────────────────

def test_unknown_category_raises():
    with pytest.raises(KeyError):
        vc.canonicalize("text", categories=["not_a_category"])


def test_empty_text_returns_empty_list():
    assert vc.canonicalize("") == []


def test_text_with_no_hits_returns_empty_list():
    assert vc.canonicalize("blue sky green grass",
                           categories=["polarity", "process"]) == []
