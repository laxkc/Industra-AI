"""Phase R-4 regression — planner routes flowchart/setup prompts
to the setup skill with FLOWCHART output type.  Without this rule the
original failing prompt ("step-by-step flowchart for setting up the
welder") falls to the general skill with a 600-token cap, which is
marginal for an open-ended answer.
"""

from __future__ import annotations

import pytest

from app.agents import output_agent as oa
from app.schemas.agent import Intent, OutputType


# ── The canonical failing prompt + near-misses ──────────────────────────────

@pytest.mark.parametrize("q", [
    "Give me a step-by-step flowchart for setting up the welder.",
    "Walk me through setup.",
    "Step by step setup guide for MIG welding.",
    "Flowchart for setting up the welder.",
    "Procedure to set up the gun.",
    "How to set up the machine.",
    "setup guide",
    "set-up steps for the welder",
])
def test_flowchart_welder_setup_routes_to_setup_flowchart(q):
    d = oa.classify(q)
    assert d.intent == Intent.SETUP, f"{q!r} → {d.intent} (expected SETUP)"
    assert d.output_type == OutputType.FLOWCHART, (
        f"{q!r} → {d.output_type} (expected FLOWCHART)"
    )


# ── Rule-precedence guards ──────────────────────────────────────────────────

def test_safety_still_beats_flowchart():
    """A safety flowchart remains a safety query (safety rules sit
    before the new setup.flowchart rule)."""
    d = oa.classify("Show me the safety steps flowchart")
    assert d.intent == Intent.SAFETY


def test_troubleshooting_symptom_beats_flowchart():
    """A flowchart for a symptom stays on the troubleshooting path."""
    d = oa.classify("Step-by-step flowchart for why the wire is not feeding")
    assert d.intent == Intent.TROUBLESHOOTING


def test_duty_cycle_beats_flowchart():
    """Duty-cycle keyword takes precedence over the flowchart rule."""
    d = oa.classify("Step-by-step explanation of duty cycle at 200 A")
    assert d.intent == Intent.DUTY_CYCLE


# ── Material-regex widening ────────────────────────────────────────────────

def test_welder_is_accepted_equipment_token():
    """``welder`` now qualifies as a setup-trigger token so phrases
    like 'what voltage to set up the welder' land on the configurator
    path instead of the generic fallback."""
    assert oa._matches_setup_for_material("what voltage to set up the welder") is True
    assert oa._matches_setup_for_material("setup for the machine") is True


def test_welder_beeping_routes_to_troubleshooting_not_setup():
    """Guard against the broadened regex stealing troubleshooting
    queries.  ``welder not feeding`` contains a troubleshooting symptom
    (``not feeding``) so the troubleshooting rule must run first."""
    d = oa.classify("welder is not feeding wire")
    assert d.intent == Intent.TROUBLESHOOTING
