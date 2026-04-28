"""Phase G — smarter conversation-history packing tests.

Verifies that:
  - Empty history yields empty PRIOR_TURNS block
  - Most-recent N turns keep full Q+A
  - Older turns keep only Q ('A: <previous answer>' marker)
  - Hard cap at HISTORY_KEEP_QUESTIONS_ONLY total turns
  - Per-answer character cap kicks in on long answers
"""
from __future__ import annotations

import pytest

from app.responder.prompt import _history_text


@pytest.fixture
def default_history_packing(monkeypatch):
    """Lock the defaults so test expectations are deterministic."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "HISTORY_KEEP_RECENT_FULL", 1)
    monkeypatch.setattr(cfg, "HISTORY_KEEP_QUESTIONS_ONLY", 4)
    monkeypatch.setattr(cfg, "HISTORY_ANSWER_MAX_CHARS", 2000)


def _h(q: str, a: str) -> dict[str, str]:
    return {"question": q, "answer": a}


def test_empty_history(default_history_packing):
    assert _history_text(None) == ""
    assert _history_text([]) == ""


def test_single_turn_full_qa(default_history_packing):
    """One turn → full Q+A (no truncation marker)."""
    out = _history_text([_h("What's the duty cycle?", "25% at 200A.")])
    assert "Q: What's the duty cycle?" in out
    assert "A: 25% at 200A." in out
    assert "<previous answer>" not in out


def test_three_turns_only_most_recent_keeps_answer(default_history_packing):
    """Default keeps 1 most-recent full; older turns get marker."""
    history = [
        _h("Q1?", "A1 long body" * 10),
        _h("Q2?", "A2 long body" * 10),
        _h("Q3?", "A3 most recent"),
    ]
    out = _history_text(history)
    assert "Q: Q1?" in out
    assert "Q: Q2?" in out
    assert "Q: Q3?" in out
    # Older answers replaced with marker.
    assert "A1 long body" not in out
    assert "A2 long body" not in out
    # Most-recent answer kept verbatim.
    assert "A: A3 most recent" in out
    # Marker appears for the older turns.
    assert out.count("<previous answer>") == 2


def test_caps_at_max_turns(default_history_packing):
    """When history > HISTORY_KEEP_QUESTIONS_ONLY, only last N kept."""
    history = [_h(f"Q{i}?", f"A{i}") for i in range(10)]
    out = _history_text(history)
    # First 6 turns (Q0-Q5) shouldn't appear.
    assert "Q: Q0?" not in out
    assert "Q: Q5?" not in out
    # Last 4 (Q6-Q9) should appear.
    for i in range(6, 10):
        assert f"Q: Q{i}?" in out


def test_answer_max_chars_truncation(default_history_packing, monkeypatch):
    """Answer body capped at HISTORY_ANSWER_MAX_CHARS for the kept turn."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "HISTORY_ANSWER_MAX_CHARS", 50)

    long_answer = "x" * 200
    out = _history_text([_h("q?", long_answer)])
    # Truncated marker (…) appears.
    assert "…" in out
    # Total kept body is at most ~50 chars.
    assert len(long_answer) > 100  # sanity: original was long
    # The 'A: ' line should not contain all 200 chars.
    assert "x" * 200 not in out


def test_increase_keep_recent_full(default_history_packing, monkeypatch):
    """Bumping HISTORY_KEEP_RECENT_FULL keeps more turns full."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "HISTORY_KEEP_RECENT_FULL", 2)

    history = [
        _h("Q1?", "A1 body"),
        _h("Q2?", "A2 body"),
        _h("Q3?", "A3 body"),
    ]
    out = _history_text(history)
    # Last 2 (Q2 and Q3) keep full.
    assert "A: A2 body" in out
    assert "A: A3 body" in out
    # Q1 still gets marker.
    assert "A1 body" not in out
    assert out.count("<previous answer>") == 1
