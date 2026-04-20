"""Phase Y-6 — structured summariser tests.

Pure-function tests — feed lightweight stubs in, assert the returned
``SessionStateContent``-shaped dict round-trips through the pydantic
model and carries the expected fields.

Covers:
  * Fresh session (no existing state) — turn_count starts at 1.
  * Rolling windows cap at 5; oldest evicted.
  * Adjacent-duplicate rules / topics are de-duped.
  * Parameter extraction from the question via the follow-up
    detector's regex (chip-bracket + free-form).
  * ``accepted_override=False`` (downgrade-ladder case) records
    ``last_artifact_accepted=False``.
  * Missing evidence / matched_rule degrades gracefully.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from app.agents import _memory
from app.schemas.agent import EvidenceChunk, Intent, OutputType, VerdictAction
from app.schemas.session_memory import SessionStateContent


# ── Lightweight stubs ──────────────────────────────────────────────────────

@dataclass
class _StubPlan:
    intent: Intent = Intent.SETUP
    output_type: OutputType = OutputType.FLOWCHART
    matched_rule: str | None = "setup.for_material"
    skill: str = "setup.md"
    raw_question: str = ""


@dataclass
class _StubVerdict:
    action: VerdictAction = VerdictAction.ACCEPT


@dataclass
class _StubResponse:
    skill_used: str = "setup.md"


@dataclass
class _StubEvidence:
    chunks: list[EvidenceChunk] = field(default_factory=list)


def _chunk(section: str = "Setup") -> EvidenceChunk:
    return EvidenceChunk(
        chunk_id="c1", chunk_type="text", page_number=7,
        section_heading=section, text="x", rrf_score=0.2,
    )


# ── Fresh session ──────────────────────────────────────────────────────────

def test_fresh_session_turn_count_starts_at_one():
    state = _memory.summarise_turn(
        plan=_StubPlan(raw_question="voltage for steel"),
        verdict=_StubVerdict(),
        response=_StubResponse(),
        evidence=_StubEvidence(chunks=[_chunk("Settings")]),
        existing_state=None,
    )
    assert state["turn_count"] == 1


def test_fresh_session_fields_pulled_from_plan():
    state = _memory.summarise_turn(
        plan=_StubPlan(
            intent=Intent.DUTY_CYCLE,
            output_type=OutputType.CALCULATOR,
            matched_rule="duty_cycle.math",
            skill="duty_cycle.md",
            raw_question="duty cycle at 200 A on 240 VAC in MIG",
        ),
        verdict=_StubVerdict(),
        response=_StubResponse(skill_used="duty_cycle.md"),
        evidence=_StubEvidence(chunks=[_chunk("Duty Cycle")]),
        existing_state=None,
    )
    assert state["last_intent"] == "duty_cycle"
    assert state["last_matched_rule"] == "duty_cycle.math"
    assert state["last_output_type"] == "calculator"
    assert state["last_skill"] == "duty_cycle.md"


def test_summariser_output_validates_through_pydantic_model():
    """Round-trip: the summariser produces a payload the
    SessionStateContent model accepts without edits."""
    state = _memory.summarise_turn(
        plan=_StubPlan(raw_question="voltage for steel"),
        verdict=_StubVerdict(),
        response=_StubResponse(),
        evidence=_StubEvidence(chunks=[_chunk()]),
    )
    validated = SessionStateContent.model_validate(state)
    assert validated.turn_count == 1
    assert validated.last_intent == "setup"


# ── Rolling windows ────────────────────────────────────────────────────────

def test_recent_topics_append_from_rule_plus_section_heading():
    state = _memory.summarise_turn(
        plan=_StubPlan(matched_rule="setup.for_material"),
        verdict=_StubVerdict(),
        response=_StubResponse(),
        evidence=_StubEvidence(chunks=[_chunk("Wire Speed")]),
        existing_state={"recent_topics": []},
    )
    assert "setup.for_material / Wire Speed" in state["recent_topics"]


def test_recent_rules_append_when_matched_rule_is_present():
    state = _memory.summarise_turn(
        plan=_StubPlan(matched_rule="setup.for_material"),
        verdict=_StubVerdict(),
        response=_StubResponse(),
        evidence=_StubEvidence(chunks=[_chunk()]),
        existing_state={"recent_rules": ["duty_cycle.math"]},
    )
    assert state["recent_rules"] == ["duty_cycle.math", "setup.for_material"]


def test_recent_rules_caps_at_five():
    prior = [f"rule.{i}" for i in range(5)]
    state = _memory.summarise_turn(
        plan=_StubPlan(matched_rule="rule.new"),
        verdict=_StubVerdict(),
        response=_StubResponse(),
        evidence=_StubEvidence(chunks=[_chunk()]),
        existing_state={"recent_rules": prior},
    )
    assert len(state["recent_rules"]) == 5
    assert state["recent_rules"][-1] == "rule.new"
    # Oldest evicted.
    assert state["recent_rules"][0] == "rule.1"


def test_recent_topics_caps_at_five_and_dedupes_adjacent():
    prior_topics = [f"topic-{i}" for i in range(5)]
    # Call twice in a row with the same topic — no-op the second time.
    state_after_first = _memory.summarise_turn(
        plan=_StubPlan(matched_rule="setup.first_time"),
        verdict=_StubVerdict(),
        response=_StubResponse(),
        evidence=_StubEvidence(chunks=[_chunk("Onboarding")]),
        existing_state={"recent_topics": prior_topics},
    )
    assert len(state_after_first["recent_topics"]) == 5  # capped
    # Re-run with the same inputs → adjacent duplicate suppressed.
    state_after_second = _memory.summarise_turn(
        plan=_StubPlan(matched_rule="setup.first_time"),
        verdict=_StubVerdict(),
        response=_StubResponse(),
        evidence=_StubEvidence(chunks=[_chunk("Onboarding")]),
        existing_state=state_after_first,
    )
    assert state_after_second["recent_topics"] == state_after_first["recent_topics"]


def test_matched_rule_none_omits_recent_rules_update():
    state = _memory.summarise_turn(
        plan=_StubPlan(matched_rule=None),
        verdict=_StubVerdict(),
        response=_StubResponse(),
        evidence=_StubEvidence(chunks=[_chunk()]),
        existing_state={"recent_rules": ["setup.for_material"]},
    )
    # Prior list preserved unchanged.
    assert state["recent_rules"] == ["setup.for_material"]


# ── Parameter extraction ───────────────────────────────────────────────────

def test_last_parameters_extracted_from_free_form_question():
    state = _memory.summarise_turn(
        plan=_StubPlan(raw_question="set up for 1/4 inch mild steel on 240 VAC in MIG"),
        verdict=_StubVerdict(),
        response=_StubResponse(),
        evidence=_StubEvidence(chunks=[_chunk()]),
    )
    params = state["last_parameters"]
    assert params.get("process") == "MIG"
    assert "mild steel" in (params.get("material", "") or "").lower()
    assert "1/4" in (params.get("thickness", "") or "")
    assert "240" in (params.get("voltage", "") or "")


def test_last_parameters_extracted_from_bracket_tokens_override_free_form():
    state = _memory.summarise_turn(
        plan=_StubPlan(
            raw_question="setup question [process=TIG] [material=aluminum]",
        ),
        verdict=_StubVerdict(),
        response=_StubResponse(),
        evidence=_StubEvidence(chunks=[_chunk()]),
    )
    params = state["last_parameters"]
    # Bracket values win.
    assert params["process"] == "TIG"
    assert params["material"] == "aluminum"


# ── Verdict handling ───────────────────────────────────────────────────────

def test_accepted_true_on_normal_accept():
    state = _memory.summarise_turn(
        plan=_StubPlan(),
        verdict=_StubVerdict(action=VerdictAction.ACCEPT),
        response=_StubResponse(),
        evidence=_StubEvidence(chunks=[_chunk()]),
    )
    assert state["last_artifact_accepted"] is True


def test_accepted_override_false_marks_downgrade():
    """Phase W-13 downgrade-ladder rung-4 accepts should mark the
    turn as a degraded accept so future follow-ups know."""
    state = _memory.summarise_turn(
        plan=_StubPlan(),
        verdict=_StubVerdict(action=VerdictAction.ACCEPT),
        response=_StubResponse(),
        evidence=_StubEvidence(chunks=[_chunk()]),
        accepted_override=False,
    )
    assert state["last_artifact_accepted"] is False


def test_non_accept_verdict_yields_accepted_false_default():
    state = _memory.summarise_turn(
        plan=_StubPlan(),
        verdict=_StubVerdict(action=VerdictAction.REDO),
        response=_StubResponse(),
        evidence=_StubEvidence(chunks=[_chunk()]),
    )
    # Y-7 only invokes the summariser on ACCEPT turns, but the
    # function stays honest about what it saw.
    assert state["last_artifact_accepted"] is False


# ── Evidence edge cases ────────────────────────────────────────────────────

def test_missing_evidence_still_produces_valid_state():
    state = _memory.summarise_turn(
        plan=_StubPlan(matched_rule="setup.first_time"),
        verdict=_StubVerdict(),
        response=_StubResponse(),
        evidence=None,
    )
    # Topic falls back to just the rule name.
    assert state["recent_topics"] == ["setup.first_time"]


def test_evidence_with_empty_chunks_still_works():
    state = _memory.summarise_turn(
        plan=_StubPlan(matched_rule="setup.for_material"),
        verdict=_StubVerdict(),
        response=_StubResponse(),
        evidence=_StubEvidence(chunks=[]),
    )
    assert state["recent_topics"] == ["setup.for_material"]


# ── Turn count progression ────────────────────────────────────────────────

def test_turn_count_increments_across_multiple_calls():
    state = None
    for _ in range(3):
        state = _memory.summarise_turn(
            plan=_StubPlan(matched_rule=None),  # no rule → no recent_rules push
            verdict=_StubVerdict(),
            response=_StubResponse(),
            evidence=_StubEvidence(chunks=[_chunk()]),
            existing_state=state,
        )
    assert state["turn_count"] == 3


def test_turn_count_handles_corrupt_existing_state():
    """Malformed existing_state (non-int turn_count) gracefully
    restarts from 1.  A corrupt row shouldn't break the pipeline."""
    state = _memory.summarise_turn(
        plan=_StubPlan(),
        verdict=_StubVerdict(),
        response=_StubResponse(),
        evidence=_StubEvidence(chunks=[_chunk()]),
        existing_state={"turn_count": "not-an-int"},
    )
    assert state["turn_count"] == 1
