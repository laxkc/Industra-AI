"""Tests for app.agents.planner."""

from __future__ import annotations

import pytest

from app.agents import planner as pl
from app.schemas.agent import Intent, OutputType


def test_duty_cycle_plan_schedules_calculator():
    plan = pl.plan_query("What is the MIG duty cycle at 200 A on 240 VAC?")
    assert plan.intent == Intent.DUTY_CYCLE
    assert plan.skill == "duty_cycle.md"
    assert {tc.tool for tc in plan.tool_calls} == {"retrieve_chunks", "run_calculator"}


def test_troubleshooting_plan_schedules_lookup_troubleshooting():
    plan = pl.plan_query("My wire is not feeding")
    tools = {tc.tool for tc in plan.tool_calls}
    assert "lookup_troubleshooting" in tools
    assert "retrieve_chunks" in tools


def test_setup_plan_schedules_configurator_and_polarity():
    plan = pl.plan_query("What voltage for 1/4 inch steel in MIG?")
    tools = {tc.tool for tc in plan.tool_calls}
    assert "run_configurator" in tools
    assert "lookup_polarity" in tools


def test_safety_plan_schedules_safety_lookup():
    plan = pl.plan_query("What PPE is required when welding?")
    tools = {tc.tool for tc in plan.tool_calls}
    assert "lookup_safety" in tools


def test_image_explain_plan_schedules_retrieve_images():
    plan = pl.plan_query("Explain the wiring schematic on page 45")
    tools = {tc.tool for tc in plan.tool_calls}
    assert "retrieve_images" in tools


def test_general_plan_has_single_retrieval_tool():
    plan = pl.plan_query("What is the product name?")
    assert [tc.tool for tc in plan.tool_calls] == ["retrieve_chunks"]


def test_empty_question_is_fallback_plan():
    plan = pl.plan_query("")
    assert plan.source.startswith("fallback")
    assert plan.intent == Intent.GENERAL


def test_short_question_triggers_clarification():
    plan = pl.plan_query("xx")
    assert plan.needs_clarification is True
    assert plan.clarification_question is not None


def test_plan_includes_query_expansions():
    plan = pl.plan_query("wire not feeding in my mig")
    assert len(plan.query_expansions) >= 1
    assert plan.query_expansions[0] == "wire not feeding in my mig"


def test_plan_to_dict_is_serialisable():
    plan = pl.plan_query("What is the MIG duty cycle at 200 A?")
    d = plan.to_dict()
    import json
    json.dumps(d)  # must not raise


def test_tool_calls_flag_parallel():
    plan = pl.plan_query("What is the MIG duty cycle at 200 A?")
    parallel_flags = {tc.parallel for tc in plan.tool_calls}
    assert True in parallel_flags


def test_skill_filename_matches_intent():
    # Phase W-9 — polarity queries route to diagram_structural.md
    # via the OutputType override (polarity is wiring topology), not
    # setup.md.  Non-polarity setup queries still hit setup.md.
    mapping = {
        "My wire is not feeding":                      "troubleshooting.md",
        "What polarity for flux-cored?":              "diagram_structural.md",
        "What is the MIG duty cycle at 200 A?":       "duty_cycle.md",
        "What PPE is needed?":                         "safety.md",
        "Show me the polarity diagram":                "image_explainer.md",
        "What is the product name?":                   "general.md",
    }
    for q, skill in mapping.items():
        assert pl.plan_query(q).skill == skill, f"wrong skill for {q!r}"


def test_expansion_max_cap_respected():
    plan = pl.plan_query("wire not feeding in my mig", expansion_max=2)
    assert len(plan.query_expansions) <= 2
