"""Drift guard for the ``detect_intent.md`` skill content.

The skill markdown is what shapes Claude's classification, so it's the
source of truth for the "which socket" misclassification fix.  This
test pins the rules that prevented turn #13 from working before the
fix:

  - Wh-questions about geometry (no imperative verb) must NOT be
    routed to diagram by the prompt.
  - Imperative drawing verbs ("show", "draw", etc.) are the trigger
    for diagram intent.

If a future skill rewrite re-introduces the "prefer diagram on routing
queries" guidance, this test fails and forces the author to either
update the test or restate the invariant.
"""

from __future__ import annotations

from pathlib import Path

import pytest


_SKILL_PATH = (
    Path(__file__).resolve().parents[1] / "app" / "skills" / "detect_intent.md"
)


@pytest.fixture(scope="module")
def skill_text() -> str:
    return _SKILL_PATH.read_text()


def test_skill_classifies_which_socket_as_question(skill_text: str):
    """The example for 'Which socket...' must show -> question.  This was
    the literal example that drove turn #13's misclassification before
    the fix; pinning it prevents regression."""
    # Find the line that mentions the canonical wh-question example.
    lines = [
        ln for ln in skill_text.splitlines()
        if "Which socket" in ln and "ground clamp" in ln
    ]
    assert lines, "skill must keep the 'Which socket' example"
    # The example must route to question, not diagram.
    for ln in lines:
        assert "question" in ln.lower(), (
            f"'Which socket' example must route to question, got: {ln}"
        )
        assert "→ **diagram**" not in ln, (
            f"'Which socket' must NOT route to diagram (turn #13 regression): {ln}"
        )


def test_skill_drops_legacy_routing_query_to_diagram_directive(skill_text: str):
    """Pre-fix, the gotchas told the model to 'prefer diagram' on
    routing queries.  That single line caused the failure — flag any
    future re-introduction."""
    lowered = skill_text.lower()
    assert "prefer diagram" not in lowered, (
        "skill must NOT instruct model to 'prefer diagram' on routing/location "
        "queries — that's exactly the rule that misclassified turn #13."
    )


def test_skill_lists_imperative_verbs_as_diagram_trigger(skill_text: str):
    """The new shape rule keys diagram intent off imperative drawing
    verbs.  Verify those verbs appear in the diagram-intent guidance
    (any of the canonical four is enough)."""
    diagram_verbs = ("show", "draw", "illustrate", "sketch")
    assert any(v in skill_text.lower() for v in diagram_verbs), (
        "skill must mention at least one imperative drawing verb "
        f"(any of {diagram_verbs}) as the diagram-intent trigger"
    )


def test_skill_keeps_wh_question_routing_explicit(skill_text: str):
    """The skill must surface a wh-question example that demonstrates
    a question intent for a geometry-flavoured query.  Catches
    silent removals of the disambiguation guidance."""
    lowered = skill_text.lower()
    # At least one of these wh-question examples must be present in
    # the markdown — the precise wording is allowed to evolve.
    expected = (
        "where does the gas hose connect",
        "what pin is the foot pedal",
        "which polarity is correct for aluminium",
        "which socket does the ground clamp",
    )
    assert any(p in lowered for p in expected), (
        f"skill must keep at least one wh-question example "
        f"demonstrating the question intent for a geometry topic"
    )


def test_skill_keeps_imperative_drawing_examples(skill_text: str):
    """The flip side: imperative drawing requests must still route to
    diagram.  If we accidentally over-corrected and made every
    geometry question route to question, the canonical "Show wiring..."
    example would catch it."""
    lowered = skill_text.lower()
    assert "show me the wiring" in lowered or "draw the ground clamp" in lowered, (
        "skill must keep at least one imperative drawing example "
        "routing to diagram"
    )


def test_skill_still_classifies_calculator_request_correctly(skill_text: str):
    """Belt-and-suspenders: the prompt rewrite mustn't have lost the
    calculator routing example."""
    lowered = skill_text.lower()
    assert "build me a duty cycle calculator" in lowered, (
        "calculator routing example must survive the prompt rewrite"
    )
