"""Phase Y-4 — follow-up / continuation detector tests.

Covers the five cue classes independently + combinations, plus the
inheritance merge + recency window.  Pure-function tests — no
orchestrator / DB / LLM involvement.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.agents._followup import detect_followup, FollowupClassification
from app.agents._memory import MemorySnapshot, NamespaceEntry


def _snapshot(session_state: dict | None = None) -> MemorySnapshot:
    """Build a MemorySnapshot carrying an optional session_state."""
    namespaces: dict[str, NamespaceEntry] = {}
    if session_state is not None:
        namespaces["session_state"] = NamespaceEntry(
            content=dict(session_state), version=1,
            updated_at_iso=datetime.now(timezone.utc).isoformat(),
        )
    return MemorySnapshot(session_id="s-test", namespaces=namespaces)


# ── Empty input path ───────────────────────────────────────────────────────

def test_empty_memory_and_neutral_query_returns_no_followup():
    cls = detect_followup("How do I set up the welder?", _snapshot(None))
    assert cls.is_followup is False
    assert cls.confidence == 0.0
    assert cls.signals == []
    assert cls.inherited_parameters == {}
    assert cls.inherited_intent is None
    assert cls.inherited_matched_rule is None


def test_empty_memory_with_pronoun_open_still_flags_pronoun_cue():
    """Pronoun-open is a language signal; it fires even without memory
    context.  Confidence stays below 0.5 by itself so the planner
    doesn't promote yet."""
    cls = detect_followup("what about 1/4 inch steel?", _snapshot(None))
    assert "pronoun_open" in cls.signals
    assert cls.is_followup is False  # single cue → below 0.5 gate
    assert cls.confidence < 0.5


# ── Cue 1 — pronoun opens ──────────────────────────────────────────────────

@pytest.mark.parametrize("query", [
    "what about 1/4 inch steel?",
    "how about on aluminum?",
    "and for TIG?",
    "what if I switch to MIG?",
    "same for aluminum?",
    "similar for stainless?",
    "instead of MIG, what about TIG?",
])
def test_pronoun_openers_detected(query: str):
    cls = detect_followup(query, _snapshot(None))
    assert "pronoun_open" in cls.signals


# ── Cue 2 — referential continuations ──────────────────────────────────────

@pytest.mark.parametrize("query", [
    "continue",
    "tell me more",
    "keep going",
    "go on",
    "and then?",
    "what's next?",
    "more details",
    "elaborate on that",
])
def test_referential_phrases_detected(query: str):
    cls = detect_followup(query, _snapshot(None))
    assert "referential" in cls.signals


# ── Cue 3 — short query + recent memory ────────────────────────────────────

def test_short_query_with_recent_memory_fires_cue():
    state = {
        "last_intent": "setup",
        "last_matched_rule": "setup.for_material",
        "last_updated": datetime.now(timezone.utc).isoformat(),
    }
    cls = detect_followup("for aluminum?", _snapshot(state))
    assert "short_query_with_recent_context" in cls.signals


def test_short_query_without_recent_memory_does_not_fire_cue():
    cls = detect_followup("for aluminum?", _snapshot(None))
    assert "short_query_with_recent_context" not in cls.signals


def test_short_query_with_stale_memory_does_not_fire_cue():
    """Memory older than 10 minutes is treated as stale."""
    stale = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    state = {"last_intent": "setup", "last_updated": stale}
    cls = detect_followup("for aluminum?", _snapshot(state))
    assert "short_query_with_recent_context" not in cls.signals


def test_long_query_does_not_fire_short_cue():
    state = {
        "last_intent": "setup",
        "last_updated": datetime.now(timezone.utc).isoformat(),
    }
    cls = detect_followup(
        "What voltage and wire feed speed should I use for 1/4 inch mild steel in MIG?",
        _snapshot(state),
    )
    assert "short_query_with_recent_context" not in cls.signals


# ── Cue 4 — dangling bracket parameter ────────────────────────────────────

def test_bracket_token_with_little_prose_fires_dangling_cue():
    cls = detect_followup("[process=TIG] [material=mild_steel]", _snapshot(None))
    assert "dangling_parameter" in cls.signals


def test_bracket_token_with_lots_of_prose_does_not_fire_dangling_cue():
    """A chip-resumed query that also carries the original question
    (Phase X-6 concat) has enough prose that it's not "dangling"."""
    cls = detect_followup(
        "How do I set up the welder for the first time? I'm using TIG. [process=TIG]",
        _snapshot(None),
    )
    # Dangling-parameter cue needs ≤ 4 non-bracket tokens; this query has
    # many more, so the cue does NOT fire.
    assert "dangling_parameter" not in cls.signals


# ── Cue 5 — parameter swap ─────────────────────────────────────────────────

def test_parameter_swap_detects_changed_thickness():
    """Swap requires the axis to be present in BOTH memory and the
    current query with different values.  Adding a brand-new axis
    inherits cleanly but doesn't count as a swap."""
    state = {
        "last_intent": "setup",
        "last_parameters": {
            "process": "MIG", "material": "mild_steel", "thickness": "3/16 inch",
        },
        "last_updated": datetime.now(timezone.utc).isoformat(),
    }
    cls = detect_followup("what about 1/4 inch steel?", _snapshot(state))
    swap_signal = next((s for s in cls.signals if s.startswith("parameter_swap:")), None)
    assert swap_signal is not None
    # Thickness changed (3/16 → 1/4); that should be the swap signal.
    assert "thickness" in swap_signal


def test_adding_new_axis_does_not_count_as_swap():
    """Covers the inverse case: previous turn didn't mention
    thickness, current turn does — that's inheritance, not swap."""
    state = {
        "last_intent": "setup",
        "last_parameters": {"process": "MIG"},
        "last_updated": datetime.now(timezone.utc).isoformat(),
    }
    cls = detect_followup("what about 1/4 inch steel?", _snapshot(state))
    # Still a follow-up (pronoun + short + recent cues), but swap
    # doesn't fire because neither thickness nor material was in
    # memory to swap.
    swap_signal = next((s for s in cls.signals if s.startswith("parameter_swap:")), None)
    assert swap_signal is None
    # But the new thickness IS inherited forward.
    assert "thickness" in cls.inherited_parameters


def test_parameter_swap_detects_process_change():
    state = {
        "last_intent": "setup",
        "last_parameters": {"process": "MIG"},
        "last_updated": datetime.now(timezone.utc).isoformat(),
    }
    cls = detect_followup("and for TIG?", _snapshot(state))
    swap_signal = next((s for s in cls.signals if s.startswith("parameter_swap:")), None)
    assert swap_signal is not None
    assert "process" in swap_signal


def test_no_swap_when_current_value_matches_memory():
    state = {
        "last_intent": "setup",
        "last_parameters": {"process": "MIG"},
        "last_updated": datetime.now(timezone.utc).isoformat(),
    }
    cls = detect_followup("MIG settings for 1/4 inch steel", _snapshot(state))
    swap_signal = next((s for s in cls.signals if s.startswith("parameter_swap:")), None)
    # process=MIG is unchanged; thickness and material are new but
    # NOT present in last_parameters — no swap.
    assert swap_signal is None


# ── Inheritance merge ──────────────────────────────────────────────────────

def test_inherited_parameters_merge_memory_with_current():
    state = {
        "last_intent": "setup",
        "last_matched_rule": "setup.for_material",
        "last_parameters": {"process": "MIG", "material": "mild_steel"},
        "last_updated": datetime.now(timezone.utc).isoformat(),
    }
    cls = detect_followup("what about 1/4 inch steel?", _snapshot(state))
    # New axis (thickness) filled by current; existing axes
    # (process / material) inherited; and "steel" in the current
    # query matches _FREE_MATERIAL_RE so material gets overwritten
    # to "steel" (current value wins over memory).
    assert cls.inherited_parameters["process"] == "MIG"
    assert "thickness" in cls.inherited_parameters
    # inherited_intent carries across.
    assert cls.inherited_intent == "setup"
    assert cls.inherited_matched_rule == "setup.for_material"


def test_bracket_tokens_override_free_form():
    """Chip-bracket tokens are more explicit than free-form mentions."""
    state = {
        "last_parameters": {"process": "MIG"},
        "last_updated": datetime.now(timezone.utc).isoformat(),
    }
    cls = detect_followup(
        "I want MIG instead actually no TIG [process=TIG]",
        _snapshot(state),
    )
    # Bracket token wins over free-form.
    assert cls.inherited_parameters["process"] == "TIG"


# ── Confidence stacking + gates ────────────────────────────────────────────

def test_confidence_at_follow_up_threshold_on_two_stacking_cues():
    """Pronoun-open + parameter-swap = 0.5 = exactly the follow-up gate."""
    state = {
        "last_intent": "setup",
        "last_parameters": {"process": "MIG"},
        "last_updated": datetime.now(timezone.utc).isoformat(),
    }
    cls = detect_followup("what about TIG?", _snapshot(state))
    assert cls.is_followup is True
    assert cls.confidence >= 0.5


def test_confidence_caps_at_one_on_many_stacking_cues():
    state = {
        "last_intent": "setup",
        "last_parameters": {"process": "MIG"},
        "last_updated": datetime.now(timezone.utc).isoformat(),
    }
    # Pronoun + referential + short + parameter-swap = 4 cues, capped.
    cls = detect_followup("and for TIG, continue", _snapshot(state))
    assert cls.confidence <= 1.0
    assert cls.is_followup is True


def test_single_cue_stays_below_follow_up_gate():
    """One cue alone is not enough — otherwise every pronoun-open
    would fire the follow-up path."""
    cls = detect_followup("what about the weather today?", _snapshot(None))
    assert cls.confidence < 0.5
    assert cls.is_followup is False


# ── Serialisation ─────────────────────────────────────────────────────────

def test_to_dict_roundtrip_is_typed():
    state = {
        "last_intent": "setup",
        "last_matched_rule": "setup.for_material",
        "last_parameters": {"process": "MIG"},
        "last_updated": datetime.now(timezone.utc).isoformat(),
    }
    cls = detect_followup("what about TIG?", _snapshot(state))
    d = cls.to_dict()
    assert isinstance(d["is_followup"], bool)
    assert isinstance(d["confidence"], float)
    assert isinstance(d["signals"], list)
    assert isinstance(d["inherited_parameters"], dict)
