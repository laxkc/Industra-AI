"""Tests for app.agents._skills — frontmatter parser + system prompt assembly."""

from __future__ import annotations

import pytest

from app.agents import _skills


def test_six_skills_load():
    skills = _skills.list_skills()
    assert len(skills) == 6


def test_expected_filenames():
    names = {s.filename for s in _skills.list_skills()}
    assert names == {
        "troubleshooting.md",
        "setup.md",
        "safety.md",
        "duty_cycle.md",
        "image_explainer.md",
        "general.md",
    }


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
