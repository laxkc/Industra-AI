"""Phase X-4 — conditional run_configurator on setup.first_time.

When the onboarding query carries parameters (process, material,
thickness, voltage), the planner upgrades the contract to require
``run_configurator``'s data_hit so the responder can reference
concrete defaults alongside the flowchart.  When the query is
purely procedural ("just got the welder, where do I start?"), the
configurator isn't required — the flowchart stands alone.

This file pins the upgrade logic + regression guards against over-
activation (e.g. a first-time query that mentions "welder" but no
real parameters should NOT require the configurator).
"""

from __future__ import annotations

import pytest

from app.agents import planner as pl


# ── Parameterised first-time queries → configurator required ──────────────

@pytest.mark.parametrize("query", [
    "First time setup on 1/4 inch steel in MIG",
    "Initial setup for 24 gauge mild steel at 240 VAC",
    "Brand new welder setup for aluminum",
    "Just got the welder, starting with 3/16 steel",
])
def test_parameterised_first_time_requires_configurator(query: str):
    plan = pl.plan_query(query)
    assert plan.matched_rule == "setup.first_time"
    assert plan.requires_data_tool is True
    assert "run_configurator" in plan.required_tool_names


# ── Pure onboarding (no parameters) → configurator NOT required ───────────

@pytest.mark.parametrize("query", [
    "How do I set up the welder for the first time?",
    "First time setup instructions.",
    "Brand new — where do I start?",
    "Just got it, walk me through.",
    "Unbox and set up.",
])
def test_unparameterised_first_time_does_not_require_configurator(query: str):
    plan = pl.plan_query(query)
    assert plan.matched_rule == "setup.first_time"
    # Pure onboarding has no params to configure — don't require the
    # tool's data_hit, otherwise verifier REDOs uselessly.
    assert plan.requires_data_tool is False
    assert "run_configurator" not in plan.required_tool_names


# ── Chip-resumed queries (X-5 format) also require the configurator ───────

def test_chip_bracket_tokens_activate_configurator():
    """When X-5's chip resubmit produces bracket tokens like
    ``process=TIG material=mild_steel``, those are parameter-equivalent
    — the planner must treat them as configurator input."""
    plan = pl.plan_query(
        "How do I set up the welder for the first time? "
        "[process=TIG material=mild_steel thickness=24_gauge voltage=240VAC]"
    )
    assert plan.matched_rule == "setup.first_time"
    assert plan.requires_data_tool is True
    assert "run_configurator" in plan.required_tool_names


# ── Detector pure-function tests ───────────────────────────────────────────

def test_has_configurator_parameters_detects_strong_materials():
    assert pl._has_configurator_parameters("24 gauge steel") is True
    assert pl._has_configurator_parameters("1/4 inch aluminum") is True
    assert pl._has_configurator_parameters("240 VAC input") is True


def test_has_configurator_parameters_detects_chip_tokens():
    assert pl._has_configurator_parameters("[process=TIG]") is True
    assert pl._has_configurator_parameters("[material=mild_steel]") is True


def test_has_configurator_parameters_rejects_pure_prose():
    assert pl._has_configurator_parameters("how do I set it up") is False
    assert pl._has_configurator_parameters("just got it") is False


def test_has_configurator_parameters_detects_process_mentions():
    """Process names in the broader chip-token regex count too —
    "set up my TIG welder" should schedule the configurator even
    without explicit material/voltage."""
    assert pl._has_configurator_parameters("TIG welding") is True


# ── Other intents unaffected ──────────────────────────────────────────────

def test_duty_cycle_contract_unchanged():
    """Regression guard: the X-4 upgrade only applies to
    setup.first_time; other intents' contracts are preserved."""
    plan = pl.plan_query("What is the MIG duty cycle at 200 A on 240 VAC?")
    assert plan.matched_rule == "duty_cycle.math"
    assert plan.requires_data_tool is True
    assert "run_calculator" in plan.required_tool_names


def test_setup_for_material_contract_unchanged():
    """Regression guard: setup.for_material's static contract
    (always requires run_configurator) is untouched."""
    plan = pl.plan_query("What voltage for 1/4 inch steel MIG?")
    assert plan.matched_rule == "setup.for_material"
    assert plan.requires_data_tool is True
    assert "run_configurator" in plan.required_tool_names
