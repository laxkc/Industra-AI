"""
Unit tests for services.retrieval.expand — pure Python, no I/O, no model.
"""

from __future__ import annotations

import pytest

from app.services.retrieval import expand


# ── Normalisation ────────────────────────────────────────────────────────────

def test_normalise_lowercases_and_trims():
    assert expand._normalise("  HELLO  World  ") == "hello world"


def test_normalise_strips_punctuation_but_keeps_hyphens_and_apostrophes():
    # hyphens and apostrophes survive so "flux-cored" and "bird's nest" still match
    assert expand._normalise("flux-cored wire!") == "flux-cored wire"
    assert expand._normalise("bird's nest?") == "bird's nest"


def test_normalise_empty_returns_empty():
    assert expand._normalise("") == ""
    assert expand._normalise("   ") == ""


# ── Loader ───────────────────────────────────────────────────────────────────

def test_load_synonyms_has_required_sections():
    syn = expand.load_synonyms()
    for cat in ("processes", "equipment", "symptoms", "parameters"):
        assert cat in syn, f"synonyms.json missing category {cat!r}"


def test_flat_lookup_is_bidirectional():
    flat = expand._flat_lookup()
    # "mig" → includes gmaw; "gmaw" → includes mig
    assert "mig" in flat
    assert "gmaw" in flat
    assert "gmaw" in flat["mig"]
    assert "mig" in flat["gmaw"]


def test_flat_lookup_self_is_not_in_own_alias_list():
    flat = expand._flat_lookup()
    for key, aliases in flat.items():
        assert key not in aliases, f"key {key!r} appears in its own alias list"


# ── expand_query() ───────────────────────────────────────────────────────────

def test_expand_query_empty_returns_empty():
    assert expand.expand_query("") == []
    assert expand.expand_query("   ") == []


def test_expand_query_original_is_always_first():
    result = expand.expand_query("wire not feeding in my mig")
    assert result[0] == "wire not feeding in my mig"


def test_expand_query_respects_cap_of_one():
    result = expand.expand_query("mig wire not feeding", max_expansions=1)
    assert result == ["mig wire not feeding"]


def test_expand_query_caps_at_max_expansions():
    # This query has many matchable phrases; ensure we don't exceed the cap
    result = expand.expand_query(
        "wire not feeding in my mig with porosity and spatter",
        max_expansions=4,
    )
    assert len(result) <= 4
    assert len(result) >= 2  # should at least generate one expansion


def test_expand_query_no_match_returns_original_only():
    result = expand.expand_query("completely nonsense gibberish phrasing zzzzz")
    assert result == ["completely nonsense gibberish phrasing zzzzz"]


def test_expand_query_substitutes_whole_phrase_not_substring():
    # "tig" should not match inside "tiger" — whole-phrase substitution only
    result = expand.expand_query("the tiger mascot")
    assert result == ["the tiger mascot"], (
        f"expected no expansion for substring match, got {result}"
    )


def test_expand_query_substitutes_symptom_phrase():
    # "wire not feeding" is a key → has multiple aliases
    result = expand.expand_query("wire not feeding")
    # First is original, remaining must be different, normalised-unique strings
    seen = {expand._normalise(r) for r in result}
    assert len(seen) == len(result), "expansions must be unique after normalisation"
    assert len(result) >= 2


def test_expand_query_prefers_longer_key_match():
    # "wire feed speed" is a longer key than "wire" — should match the longer first
    # The resulting expansions should preserve the original query's non-matched parts.
    result = expand.expand_query("what is the wire feed speed for steel")
    # At least one variant should contain "wfs" (alias of "wire feed speed")
    assert any("wfs" in r.lower() for r in result), f"got {result}"


def test_expand_query_substitutes_abbreviation():
    # "gmaw" is an abbreviation → expands to "mig"
    result = expand.expand_query("duty cycle for gmaw at 200A")
    assert any("mig" in r.lower() for r in result)


def test_expand_query_bidirectional_process_expansion():
    # "mig" → "gmaw" (bi-directional)
    result = expand.expand_query("how to set polarity for mig")
    assert any("gmaw" in r.lower() for r in result)


def test_expand_query_max_expansions_clamped_to_hard_cap():
    # Even if caller asks for 100, we won't produce more than MAX_EXPANSIONS
    result = expand.expand_query("mig not feeding porosity spatter", max_expansions=100)
    assert len(result) <= expand.MAX_EXPANSIONS


@pytest.mark.parametrize("bad_cap", [0, -1, -99])
def test_expand_query_non_positive_cap_still_returns_original(bad_cap):
    result = expand.expand_query("wire not feeding", max_expansions=bad_cap)
    assert result == ["wire not feeding"]
