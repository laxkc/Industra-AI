"""Tests for app.agents._skills — frontmatter parser + system prompt assembly."""

from __future__ import annotations

import pytest

from app.agents import _skills


def test_fifteen_skills_load():
    # Phase W-9 → 12, Z-5 → 13, Z-9 → 14, Z-10 → 15.
    skills = _skills.list_skills()
    assert len(skills) == 15


def test_expected_filenames():
    names = {s.filename for s in _skills.list_skills()}
    assert names == {
        "troubleshooting.md",
        "setup.md",
        "safety.md",
        "duty_cycle.md",
        "image_explainer.md",
        "general.md",
        "specs_compare.md",
        "specs.md",
        "reasoning.md",
        "verification.md",
        "diagram_structural.md",  # Phase W-9
        "diagram_spatial.md",     # Phase W-9
        "diagram_connection.md",  # Phase Z-5
        "diagram_setup.md",       # Phase Z-9
        "diagram_technique.md",   # Phase Z-10
    }


def test_diagram_structural_skill_loads():
    """Phase W-9 — structural diagram skill: Mermaid graph / classDiagram
    output with hard-grounded component labels."""
    s = _skills.get_skill("diagram_structural.md")
    assert s is not None
    assert s.intent == "setup"
    assert s.preferred_output == "diagram_structural"
    assert s.token_cap == 600


def test_diagram_spatial_skill_loads():
    """Phase W-9 — spatial diagram skill: inline SVG with coordinate-
    frame reasoning + sanitiser-safe primitive allow-list."""
    s = _skills.get_skill("diagram_spatial.md")
    assert s is not None
    assert s.intent == "setup"
    assert s.preferred_output == "diagram_spatial"
    assert s.token_cap == 700


def test_specs_compare_skill_loads_with_preferred_output_table():
    """Phase U — specs_compare.md frontmatter declares `table` as its
    preferred output.  The planner overrides the intent→skill map
    based on output_type=TABLE to pick this skill for comparisons."""
    s = _skills.get_skill("specs_compare.md")
    assert s is not None
    assert s.intent == "specs"
    assert s.preferred_output == "table"
    assert s.token_cap >= 900  # bumped from general.md's 600.


def test_reasoning_skill_loads_with_token_cap_500():
    s = _skills.get_skill("reasoning.md")
    assert s is not None
    assert s.intent == "reasoning"
    assert s.preferred_output == "text"
    assert s.token_cap == 500


def test_verification_skill_loads_with_preferred_output_card():
    """Phase V — verification.md is reserved for the LLM-refine path;
    ships as a loaded skill so a future phase can flip the
    ``use_llm_fallback`` kwarg without a new skill file."""
    s = _skills.get_skill("verification.md")
    assert s is not None
    assert s.intent == "verification"
    assert s.preferred_output == "card"
    assert s.token_cap == 300


def test_specs_skill_loads_with_card_output():
    s = _skills.get_skill("specs.md")
    assert s is not None
    assert s.intent == "specs"
    assert s.preferred_output == "card"
    assert s.token_cap == 600


def test_specs_default_skill_is_specs_md_not_general():
    """Phase V — plain specs turns go to specs.md, not general.md."""
    from app.agents import planner as pl
    plan = pl.plan_query("What are the specifications of the welder?")
    assert plan.skill == "specs.md"


def test_specs_comparison_still_routes_to_specs_compare_md():
    """Phase U override must survive the Phase V intent-map change."""
    from app.agents import planner as pl
    plan = pl.plan_query("Compare MIG, TIG, and Stick welding specifications.")
    assert plan.skill == "specs_compare.md"


def test_diagram_structural_query_routes_to_diagram_structural_md():
    """Phase W-9 — OutputType.DIAGRAM_STRUCTURAL overrides the
    intent-default skill so the responder's system prompt carries
    the structural-diagram body, not setup.md's configurator body."""
    from app.agents import planner as pl
    plan = pl.plan_query("How is the wire feeder connected to the power source?")
    assert plan.skill == "diagram_structural.md"


def test_diagram_spatial_query_routes_to_diagram_spatial_md():
    """Phase W-9 — same override pattern for SVG / spatial turns."""
    from app.agents import planner as pl
    plan = pl.plan_query("How should I hold the gun for a vertical weld?")
    assert plan.skill == "diagram_spatial.md"


def test_polarity_query_routes_to_diagram_structural_md():
    """Phase W-9 — polarity was retargeted to DIAGRAM_STRUCTURAL in
    W-8; the skill override must follow so the responder doesn't fall
    back to the default setup.md prompt when asked which socket."""
    from app.agents import planner as pl
    plan = pl.plan_query("Which socket does the ground clamp go into?")
    assert plan.skill == "diagram_structural.md"


def test_troubleshooting_frontmatter_parsed():
    s = _skills.get_skill("troubleshooting.md")
    assert s is not None
    assert s.intent == "troubleshooting"
    assert s.preferred_output == "flowchart"
    assert s.token_cap == 500
    assert s.version >= 1


def test_get_skill_returns_none_for_unknown():
    assert _skills.get_skill("nonexistent.md") is None


def test_default_skill_is_general():
    assert _skills.default_skill().filename == "general.md"


def test_skill_for_intent_matches():
    s = _skills.skill_for_intent("safety")
    assert s is not None and s.filename == "safety.md"


def test_skill_for_intent_unknown_returns_none():
    assert _skills.skill_for_intent("not_a_real_intent") is None


def test_render_system_prompt_includes_house_style():
    s = _skills.get_skill("troubleshooting.md")
    prompt = _skills.render_system_prompt(s)
    # House-style signals
    assert "Never start a sentence with" in prompt
    # Skill body signals
    assert "Troubleshooting Skill" in prompt
    # House rules appear before the skill body
    assert prompt.index("Never start a sentence") < prompt.index("Troubleshooting Skill")


def test_frontmatter_without_fence_still_loads_as_body():
    """_parse_frontmatter degrades gracefully when no --- fences exist."""
    front, body = _skills._parse_frontmatter("# Plain header\nno fences")
    assert front == {}
    assert body == "# Plain header\nno fences"


def test_frontmatter_ignores_malformed_lines():
    raw = "---\nkey: value\nno-colon-line\nother: two\n---\nbody"
    front, body = _skills._parse_frontmatter(raw)
    assert front == {"key": "value", "other": "two"}
    assert body == "body"


def test_reload_skills_clears_cache(monkeypatch, tmp_path):
    _skills.reload_skills()
    first = _skills.list_skills()
    _skills.reload_skills()
    second = _skills.list_skills()
    # After reload they should still load — sanity check the reload path doesn't break.
    assert len(first) == len(second)
