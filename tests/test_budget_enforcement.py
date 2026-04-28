"""Phase D — pre-call token budget enforcement tests.

Verifies that:
  - enforce_budget() is a no-op when input is under the cap
  - it trims history first when over
  - it trims evidence (drops chunks from the end) when history-only isn't enough
  - the floor protects evidence from going below MIN_EVIDENCE_AFTER_TRIM
  - BudgetReport carries the trim_reason string
"""
from __future__ import annotations

import pytest

from app.responder import (
    BudgetReport,
    enforce_budget,
    estimate_input_tokens_for_plan_event,
)


_TINY_TOOL = {"name": "submit_response", "input_schema": {"type": "object"}}


def _evidence_block(n_chunks: int, chars_per_chunk: int) -> str:
    """Build a deterministic evidence block — N chunks of fixed size,
    separated by blank lines."""
    return "\n\n".join(
        f"[page={i+1} section='S']\n{'x' * chars_per_chunk}\n"
        for i in range(n_chunks)
    )


def _history(n_turns: int, chars_per_answer: int) -> list[dict[str, str]]:
    return [
        {"question": f"q{i}", "answer": "y" * chars_per_answer}
        for i in range(n_turns)
    ]


def test_under_cap_is_noop(monkeypatch):
    """When the estimated total fits under the cap, no trim happens."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "PER_TURN_INPUT_TOKEN_CAP", 10000)

    report = enforce_budget(
        system_prompt="short prompt",
        tool_schema=_TINY_TOOL,
        evidence_block=_evidence_block(3, 200),  # ~200 tokens
        history=_history(2, 300),                # ~150 tokens
        question="What is X?",
    )
    assert isinstance(report, BudgetReport)
    assert report.trimmed_history is False
    assert report.trimmed_evidence is False
    assert report.trim_reason == ""
    assert report.evidence_after_trim  # not empty


def test_over_cap_trims_history_first(monkeypatch):
    """When over cap, history is trimmed before evidence."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "PER_TURN_INPUT_TOKEN_CAP", 1000)
    monkeypatch.setattr(cfg, "MIN_EVIDENCE_AFTER_TRIM", 100)

    report = enforce_budget(
        system_prompt="x" * 400,        # ~100 tokens
        tool_schema=_TINY_TOOL,
        evidence_block="z" * 1200,      # ~300 tokens
        history=_history(4, 4000),      # massive history (~4000 tokens)
        question="q",
    )
    assert report.trimmed_history is True
    # Evidence might also have been trimmed if history alone wasn't enough.
    assert report.trim_reason in ("history", "history+evidence")


def test_evidence_trim_when_history_alone_not_enough(monkeypatch):
    """No history but huge evidence → evidence-only trim."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "PER_TURN_INPUT_TOKEN_CAP", 500)
    monkeypatch.setattr(cfg, "MIN_EVIDENCE_AFTER_TRIM", 50)

    report = enforce_budget(
        system_prompt="x" * 400,        # ~100 tokens
        tool_schema=_TINY_TOOL,
        evidence_block=_evidence_block(10, 800),  # ~10 chunks * 200 tokens = 2000
        history=None,
        question="q",
    )
    assert report.trimmed_history is False
    assert report.trimmed_evidence is True
    assert report.trim_reason == "evidence"
    # Evidence should be smaller after trim than before.
    assert len(report.evidence_after_trim) < 10 * 800


def test_evidence_floor_protected(monkeypatch):
    """Even when over the cap, evidence never trims below the floor —
    better to fail loud than ship an empty prompt."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "PER_TURN_INPUT_TOKEN_CAP", 100)   # tiny cap
    monkeypatch.setattr(cfg, "MIN_EVIDENCE_AFTER_TRIM", 500)    # generous floor

    report = enforce_budget(
        system_prompt="x" * 4000,      # huge fixed cost
        tool_schema=_TINY_TOOL,
        evidence_block=_evidence_block(5, 800),
        history=None,
        question="q",
    )
    # Floor protects: evidence still has content.
    assert report.evidence_after_trim
    # Total may STILL exceed cap because floor takes precedence.
    assert report.trimmed_evidence is True


def test_estimator_helper(monkeypatch):
    """The plan-event helper returns the same heuristic estimate."""
    n_tokens = estimate_input_tokens_for_plan_event(
        system_prompt="x" * 400,
        tool_schema=_TINY_TOOL,
        evidence_block="y" * 200,
        history=None,
        question="z",
    )
    # 400/4 + tiny tool + 200/4 + 1 = ~150-200
    assert 100 < n_tokens < 300
