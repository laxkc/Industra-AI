"""Phase U regression — comparison queries route to Intent.SPECS +
OutputType.TABLE with the dedicated `specs_compare.md` skill.

Pre-Phase-U the query "Compare MIG, TIG, and Stick welding
specifications." fell to `specs.spec` (CARD) because the rule table
had no comparison entry.  CARD's one-value-per-row shape can't fit a
multi-entity comparison, so Claude silently dropped the artifact and
emitted prose.
"""

from __future__ import annotations

import pytest

from app.agents import output_agent as oa
from app.agents import planner as pl
from app.schemas.agent import Intent, OutputType


# ── Canonical failing prompt + near-misses ──────────────────────────────────

def test_compare_mig_tig_stick_routes_to_specs_table():
    d = oa.classify("Compare MIG, TIG, and Stick welding specifications.")
    assert d.intent == Intent.SPECS
    assert d.output_type == OutputType.TABLE
    assert d.matched_rule == "specs.comparison"


@pytest.mark.parametrize("q", [
    "Compare the duty cycles of the three processes.",
    "Comparing solid wire versus flux-cored performance.",
    "Comparison of TIG and Stick current ranges.",
    "MIG versus TIG for aluminum.",
    "MIG vs Stick duty cycle.",
    "MIG vs. TIG on 1/8 inch steel.",
    "Difference between short-circuit and globular transfer.",
    "Differences between MIG and TIG materials.",
    "Side-by-side on MIG, TIG, Stick max amperage.",
    "How do MIG and TIG differ in current range?",
])
def test_comparison_keyword_variants_route_to_table(q):
    d = oa.classify(q)
    assert d.output_type == OutputType.TABLE, (
        f"{q!r} → {d.output_type} (expected TABLE)"
    )


# ── Rule-precedence guards ──────────────────────────────────────────────────

def test_comparison_rule_order_respects_safety():
    """Safety rules sit at the top of _RULES and must still win when
    a comparison keyword is present in a safety query."""
    d = oa.classify("Compare the safety warnings for MIG and TIG.")
    assert d.intent == Intent.SAFETY


def test_comparison_rule_beats_troubleshooting_when_user_asks_for_a_comparison():
    """When the user explicitly asks for a comparison, respect it —
    even over a troubleshooting symptom keyword.  A user who types
    'compare the causes of wire not feeding' wants a side-by-side
    table of causes, not a single-cause flowchart.

    Safety rules still beat comparison (tested separately)."""
    d = oa.classify("Compare the causes of wire not feeding.")
    assert d.intent == Intent.SPECS
    assert d.output_type == OutputType.TABLE


def test_comparison_rule_does_not_steal_non_comparison_specs():
    """Plain 'specifications' still goes to CARD, not TABLE.  Phase U
    only diverges on comparison-keyed prompts."""
    d = oa.classify("What are the specifications of the welder?")
    assert d.output_type == OutputType.CARD
    assert d.matched_rule == "specs.spec"


def test_comparison_rule_wins_over_setup_flowchart_when_both_match():
    """When both 'compare' and 'step-by-step' keywords are present,
    the explicit compare request takes precedence.  The user asked
    for a side-by-side; give them a table (not a flowchart).
    Unambiguous flowchart requests without a compare keyword still
    route to FLOWCHART (tested in `test_output_agent_flowchart.py`)."""
    d = oa.classify("Step-by-step procedure to compare MIG and TIG setup.")
    assert d.output_type == OutputType.TABLE


# ── Planner skill override ──────────────────────────────────────────────────

def test_specs_table_plan_uses_specs_compare_skill():
    """Intent.SPECS + OutputType.TABLE → skill=specs_compare.md, not
    the intent-map default of general.md."""
    plan = pl.plan_query("Compare MIG, TIG, and Stick welding specifications.")
    assert plan.intent == Intent.SPECS
    assert plan.output_type == OutputType.TABLE
    assert plan.skill == "specs_compare.md"


def test_plain_specs_plan_uses_specs_skill():
    """Phase V — non-comparison SPECS turns now route to specs.md
    (Phase V replaced the Phase-B general.md fallback).  The Phase U
    TABLE override still picks specs_compare.md for comparisons."""
    plan = pl.plan_query("What are the specifications of the welder?")
    assert plan.intent == Intent.SPECS
    assert plan.skill == "specs.md"


def test_specs_table_plan_schedules_retrieval():
    """Phase U doesn't add a new tool — retrieval carries the data.
    Confirm the SPECS tool plan still includes retrieve_chunks."""
    plan = pl.plan_query("Compare MIG and TIG specifications.")
    tool_names = [tc.tool for tc in plan.tool_calls]
    assert "retrieve_chunks" in tool_names
