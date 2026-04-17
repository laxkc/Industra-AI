"""Tests for app.agents._reproducibility."""

from __future__ import annotations

import pytest

from app.agents import _reproducibility as rep


def test_snapshot_has_prompts_and_data_keys():
    snap = rep.snapshot()
    assert "prompts" in snap
    assert "data" in snap
    assert "schema_version" in snap


def test_prompt_versions_covers_all_skills():
    versions = rep.prompt_versions()
    # Every skill file should appear as "skill:<filename>" with a string version.
    expected = {
        "skill:troubleshooting.md",
        "skill:setup.md",
        "skill:safety.md",
        "skill:duty_cycle.md",
        "skill:image_explainer.md",
        "skill:general.md",
    }
    for key in expected:
        assert key in versions, f"missing {key} in prompt_versions"


def test_prompt_versions_includes_code_level_prompts():
    versions = rep.prompt_versions()
    for key in ("planner", "responder_tool_schema", "responder", "verifier"):
        assert key in versions
        # Code-level prompts hash to a fixed-length short string.
        assert len(versions[key]) == 8


def test_prompt_versions_are_stable():
    a = rep.prompt_versions()
    b = rep.prompt_versions()
    assert a == b  # deterministic between calls without code changes


def test_data_versions_covers_every_registered_file():
    versions = rep.data_versions()
    for key in (
        "data:synonyms.json",
        "data:duty_cycle_curves.json",
        "data:polarity_matrix.json",
        "data:welding_settings.json",
        "data:safety_notices.json",
        "data:troubleshooting_index.json",
    ):
        assert key in versions


def test_data_versions_are_integers():
    for k, v in rep.data_versions().items():
        assert isinstance(v, int), f"{k} → {v!r} is not int"


def test_snapshot_schema_version_is_one():
    snap = rep.snapshot()
    assert snap["schema_version"] == 1
