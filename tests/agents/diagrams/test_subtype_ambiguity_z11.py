"""Phase Z-11 — subtype ambiguity extension.

The existing detector fires on spatial ∧ structural cue collision.
Z-11 adds: two or more task-specific rule cues (connection /
setup_steps / technique) matching the same query triggers the
clarifier — but ONLY when their feature flags are on, so a user
can't be asked to pick between features that aren't live.
"""

from __future__ import annotations

import pytest

from app.agents import output_agent as oa
from app.agents import planner as pl


# ── Feature-flag fixtures ─────────────────────────────────────────────────

@pytest.fixture
def all_task_flags_on(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_CONNECTION_ENABLED", True)
    monkeypatch.setattr(cfg, "DIAGRAM_SETUP_STEPS_ENABLED", True)
    monkeypatch.setattr(cfg, "DIAGRAM_TECHNIQUE_ENABLED", True)


@pytest.fixture
def all_task_flags_off(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_CONNECTION_ENABLED", False)
    monkeypatch.setattr(cfg, "DIAGRAM_SETUP_STEPS_ENABLED", False)
    monkeypatch.setattr(cfg, "DIAGRAM_TECHNIQUE_ENABLED", False)


# ── Pre-Z behaviour still works ──────────────────────────────────────────

def test_spatial_plus_structural_still_fires(all_task_flags_off):
    """W-9 gate — both generic cue families match."""
    q = "how is the torch connected and how do I hold it for overhead welding"
    assert oa.detect_subtype_ambiguity(q) is True


# ── Task-specific collisions (Z-11) ──────────────────────────────────────

def test_connection_plus_setup_steps_collision(all_task_flags_on):
    """'step-by-step how to connect the MIG torch' — both cues
    fire.  The user's intent could be either the ordered
    assembly flow or the topology diagram."""
    q = "step-by-step how to connect the MIG torch"
    assert oa.detect_subtype_ambiguity(q) is True


def test_connection_plus_technique_collision(all_task_flags_on):
    """'connect the torch and what angle for 7018' — both cues."""
    q = "how to connect the MIG torch and what angle for 7018"
    assert oa.detect_subtype_ambiguity(q) is True


def test_setup_plus_technique_collision(all_task_flags_on):
    """'step-by-step setup with torch angle' — both cues."""
    q = "step-by-step setup, what torch angle for aluminum TIG"
    assert oa.detect_subtype_ambiguity(q) is True


def test_three_way_collision_also_fires(all_task_flags_on):
    q = ("step-by-step, how to connect the MIG torch, "
         "what angle for 7018 push technique")
    assert oa.detect_subtype_ambiguity(q) is True


# ── Collision suppressed when flags are off ──────────────────────────────

def test_collision_ignored_when_all_flags_off(all_task_flags_off):
    """Turn all three Z task-flags off → the collision detector
    treats task-specific cues as invisible so the user isn't
    asked to pick between rules that can't actually fire."""
    q = "step-by-step how to connect the MIG torch"
    # Neither task-specific cue contributes because their flags are off;
    # spatial + structural also don't both fire here → no ambiguity.
    assert oa.detect_subtype_ambiguity(q) is False


def test_collision_ignored_when_only_one_flag_on(monkeypatch):
    """A single rule firing is NOT ambiguity — need ≥ 2."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_CONNECTION_ENABLED", True)
    monkeypatch.setattr(cfg, "DIAGRAM_SETUP_STEPS_ENABLED", False)
    monkeypatch.setattr(cfg, "DIAGRAM_TECHNIQUE_ENABLED", False)
    q = "step-by-step how to connect the MIG torch"
    # Only connection's cue contributes.
    assert oa.detect_subtype_ambiguity(q) is False


# ── Unambiguous queries remain untouched ─────────────────────────────────

def test_pure_connection_query_not_ambiguous(all_task_flags_on):
    q = "how do I connect the MIG torch to the gas bottle"
    assert oa.detect_subtype_ambiguity(q) is False


def test_pure_technique_query_not_ambiguous(all_task_flags_on):
    q = "what angle for 7018 flat weld"
    assert oa.detect_subtype_ambiguity(q) is False


def test_pure_setup_steps_query_not_ambiguous(all_task_flags_on):
    q = "step-by-step setup for 1/8 inch mild steel MIG"
    assert oa.detect_subtype_ambiguity(q) is False


# ── Planner integration — clarifier message ──────────────────────────────

def test_planner_clarifier_mentions_all_three_options(all_task_flags_on):
    """The new message surfaces connections + setup + technique so
    the user can pick whichever flavor they want."""
    plan = pl.plan_query(
        "step-by-step how to connect the MIG torch and what angle for 7018",
    )
    assert plan.needs_clarification is True
    q = (plan.clarification_question or "").lower()
    # All three option categories appear.
    assert "connect" in q or "wiring" in q
    assert "setup" in q or "ordered" in q or "step" in q
    assert "angle" in q or "direction" in q or "motion" in q or "technique" in q


def test_planner_pre_z_ambiguity_still_clarifies(all_task_flags_off):
    """Pre-Z spatial-vs-structural behaviour stays unchanged with
    flags off — the existing test_diagram_subtype_routing.py
    coverage isn't regressed."""
    plan = pl.plan_query(
        "How is the torch connected, and how do I hold it for overhead welding?",
    )
    assert plan.needs_clarification is True
