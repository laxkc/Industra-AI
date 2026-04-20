"""Phase V-1 regression — the planner attaches the execution
contract the verifier enforces: ``requires_data_tool``,
``required_tool_names``, ``requires_reasoning``,
``expected_artifact_type``.

Without this the verifier can't distinguish a turn that legitimately
omitted a data tool (general question, retrieval-only) from one
that skipped a required lookup (duty cycle without run_calculator).
"""

from __future__ import annotations

import pytest

from app.agents import output_agent as _oa
from app.agents import planner as pl
from app.schemas.agent import Intent, OutputType


def test_duty_cycle_plan_requires_run_calculator():
    plan = pl.plan_query("What is the MIG duty cycle at 200 A on 240 VAC?")
    assert plan.intent == Intent.DUTY_CYCLE
    assert plan.requires_data_tool is True
    assert "run_calculator" in plan.required_tool_names
    assert plan.expected_artifact_type == OutputType.CALCULATOR


def test_comparison_plan_requires_reasoning_and_expects_table():
    plan = pl.plan_query("Compare MIG, TIG, and Stick welding specifications.")
    assert plan.expected_artifact_type == OutputType.TABLE
    assert plan.requires_reasoning is True
    # Comparison is retrieval-only — no specific data tool required.
    assert plan.requires_data_tool is False


def test_safety_plan_has_no_artifact_expectation():
    plan = pl.plan_query("What PPE is required for welding?")
    assert plan.intent == Intent.SAFETY
    assert plan.expected_artifact_type is None
    assert plan.requires_data_tool is False


def test_setup_for_material_plan_requires_run_configurator():
    plan = pl.plan_query("Voltage for 1/4 inch steel MIG.")
    assert plan.intent == Intent.SETUP
    assert plan.expected_artifact_type == OutputType.CONFIGURATOR
    assert plan.requires_data_tool is True
    assert "run_configurator" in plan.required_tool_names


def test_troubleshooting_plan_requires_lookup_and_reasoning():
    plan = pl.plan_query("My wire is not feeding.")
    assert plan.intent == Intent.TROUBLESHOOTING
    assert plan.expected_artifact_type == OutputType.FLOWCHART
    assert plan.requires_data_tool is True
    assert "lookup_troubleshooting" in plan.required_tool_names
    assert plan.requires_reasoning is True


def test_fallback_plan_carries_noop_contract():
    """Queries that don't match any rule fall back to GENERAL/TEXT with
    the no-op default contract.  Phase V must not accidentally flip
    ``requires_data_tool`` on for the fallback path."""
    plan = pl.plan_query("xx")  # too short / no matching rule
    assert plan.requires_data_tool is False
    assert plan.required_tool_names == []
    assert plan.requires_reasoning is False
    assert plan.expected_artifact_type is None


def test_plan_to_dict_serialises_new_contract_fields():
    plan = pl.plan_query("Compare MIG and TIG specifications.")
    d = plan.to_dict()
    assert d["requires_reasoning"] is True
    assert d["expected_artifact_type"] == "table"
    assert d["requires_data_tool"] is False
    assert d["required_tool_names"] == []


def test_contract_for_returns_default_on_missing_rule():
    c = _oa.contract_for(None)
    assert c.requires_data_tool is False
    assert c.expected_artifact_type is None
    c2 = _oa.contract_for("not.a.real.rule")
    assert c2.requires_data_tool is False


# ── Phase W-5: is_generative_artifact property (v2 I-1) ─────────────────────

def test_flowchart_plan_is_generative_artifact():
    """Troubleshooting + setup-flowchart rules emit flowcharts —
    these proceed on thin evidence per the v2 I-1 bypass."""
    plan = pl.plan_query("My wire is not feeding.")
    assert plan.expected_artifact_type == OutputType.FLOWCHART
    assert plan.is_generative_artifact is True


def test_duty_cycle_plan_is_not_generative_artifact():
    """Calculator artifacts are retrieval-grounded (values come from
    run_calculator's data_hit); they are NOT generative."""
    plan = pl.plan_query("What is the MIG duty cycle at 200 A on 240 VAC?")
    assert plan.expected_artifact_type == OutputType.CALCULATOR
    assert plan.is_generative_artifact is False


def test_comparison_plan_is_not_generative_artifact():
    """Comparison tables pull column values from chunks/data_hits —
    the bypass would hide a genuine retrieval failure on these."""
    plan = pl.plan_query("Compare MIG, TIG, and Stick welding specifications.")
    assert plan.expected_artifact_type == OutputType.TABLE
    assert plan.is_generative_artifact is False


def test_fallback_plan_is_not_generative_artifact():
    """Fallback plans carry no expected_artifact_type — explicitly
    non-generative so they clarify normally on thin evidence."""
    plan = pl.plan_query("xx")
    assert plan.expected_artifact_type is None
    assert plan.is_generative_artifact is False


# ── Phase W-7: new diagram subtypes register as generative ─────────────────

def test_diagram_structural_is_generative():
    """Synthetic plan with DIAGRAM_STRUCTURAL must register as
    generative so the v2 I-1 bypass applies to it once W-8 routes
    queries into this subtype."""
    from app.schemas.agent import Intent, Plan
    p = Plan(
        intent=Intent.GENERAL,
        output_type=OutputType.DIAGRAM_STRUCTURAL,
        skill="general.md",
        confidence=0.8,
        expected_artifact_type=OutputType.DIAGRAM_STRUCTURAL,
    )
    assert p.is_generative_artifact is True


def test_diagram_spatial_is_generative():
    from app.schemas.agent import Intent, Plan
    p = Plan(
        intent=Intent.GENERAL,
        output_type=OutputType.DIAGRAM_SPATIAL,
        skill="general.md",
        confidence=0.8,
        expected_artifact_type=OutputType.DIAGRAM_SPATIAL,
    )
    assert p.is_generative_artifact is True
