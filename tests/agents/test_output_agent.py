"""Tests for app.agents.output_agent."""

from __future__ import annotations

import pytest

from app.agents import output_agent as oa
from app.schemas.agent import Intent, OutputType


@pytest.mark.parametrize("q, intent, out", [
    ("What is the MIG duty cycle at 200 A on 240 VAC?",
        Intent.DUTY_CYCLE, OutputType.CALCULATOR),
    ("How long can I weld continuously on 240 VAC?",
        Intent.DUTY_CYCLE, OutputType.CALCULATOR),
    ("What rest time is needed at 100 A?",
        Intent.DUTY_CYCLE, OutputType.CALCULATOR),
])
def test_duty_cycle_rules(q, intent, out):
    d = oa.classify(q)
    assert d.intent == intent
    assert d.output_type == out


@pytest.mark.parametrize("q", [
    "What polarity is required for flux-cored welding?",
    "DCEP or DCEN for MIG with solid wire?",
    "Which socket does the ground clamp go into?",
])
def test_polarity_rules(q):
    d = oa.classify(q)
    assert d.intent == Intent.SETUP
    # Phase W-8 retargets polarity from legacy DIAGRAM to
    # DIAGRAM_STRUCTURAL (polarity is wiring topology, no geometry).
    assert d.output_type == OutputType.DIAGRAM_STRUCTURAL


@pytest.mark.parametrize("q", [
    "What voltage should I use for 1/4 inch steel in MIG?",
    "What wire speed settings for aluminum thickness 3/16?",
    "Settings for flux-cored welding on mild steel",
])
def test_setup_for_material_configurator(q):
    d = oa.classify(q)
    assert d.output_type == OutputType.CONFIGURATOR


@pytest.mark.parametrize("q, out", [
    ("What SCFH should I set for MIG?",                        OutputType.CARD),
    ("What is the gas flow for TIG?",                          OutputType.CARD),
    ("Feed tensioner setting for solid wire?",                 OutputType.CARD),
    ("What is the welding current range for MIG on 240 VAC?",  OutputType.CARD),
])
def test_setup_card_rules(q, out):
    d = oa.classify(q)
    assert d.intent == Intent.SETUP
    assert d.output_type == out


@pytest.mark.parametrize("q", [
    "My wire is not feeding",
    "There is excessive spatter in my welds",
    "Why am I getting porosity?",
    "The wire creates a bird's nest",
    "LCD does not light when switched on",
])
def test_troubleshooting_rules(q):
    d = oa.classify(q)
    assert d.intent == Intent.TROUBLESHOOTING
    assert d.output_type == OutputType.FLOWCHART


@pytest.mark.parametrize("q", [
    "What are the dangers of welding fume exposure?",
    "What PPE is required?",
    "What shade lens do I need?",
    "Is this welder approved for outdoor use?",
    "How far should combustibles be from the work area?",
])
def test_safety_rules(q):
    d = oa.classify(q)
    assert d.intent == Intent.SAFETY


@pytest.mark.parametrize("q", [
    "Explain the wiring schematic on page 45",
    "Show me the polarity diagram",
    "What's in the figure on page 12?",
])
def test_image_explain_rules(q):
    d = oa.classify(q)
    assert d.intent == Intent.IMAGE_EXPLAIN


def test_unclassified_falls_back():
    d = oa.classify("What is the product name of this welder?")
    assert d.intent == Intent.GENERAL
    assert d.output_type == OutputType.TEXT
    assert d.source == "fallback"


def test_empty_question_is_fallback_with_zero_confidence():
    d = oa.classify("")
    assert d.source == "fallback"
    assert d.confidence == 0.0


def test_rule_match_has_high_confidence():
    d = oa.classify("What is the MIG duty cycle at 200 A?")
    assert d.source == "rule"
    assert d.confidence >= 0.8


def test_classifier_returns_matched_rule_name():
    d = oa.classify("My wire is not feeding")
    assert d.matched_rule is not None
    assert "troubleshooting" in d.matched_rule


def test_safety_beats_setup_ordering():
    """Ensure 'safety settings for gas' routes to SAFETY, not SETUP."""
    d = oa.classify("Are there safety warnings for gas shielded welding?")
    assert d.intent == Intent.SAFETY
