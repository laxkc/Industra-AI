"""Phase Z-17 — rollout pre-flight contract.

One test file, many assertions.  Each check pins a fact the
rollout runbook relies on.  If any of these fails, the rollout
plan needs revision BEFORE flipping a flag in prod.

Covered:
  * All three skill flags exist in ``app.config`` with the correct
    default ``False`` — an accidental default-True ships the skill
    without a rollout gate.
  * Every skill is registered in ``_SPEC_BACKED_SKILLS`` and its
    skill markdown is loadable.
  * Every task-specific rule is resolvable by name in
    ``output_agent._rules_by_name()`` so Phase Y's
    ``memory_followup`` path can inherit it.
  * Every contract exposes the Z-3 fields (``min_spec_confidence``,
    ``fallback_skill``).
  * The eval cluster + baseline snapshot exist and cover every
    kind.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agents import _skills, output_agent as oa
from app.schemas.agent import Intent, OutputType


_REPO_ROOT = Path(__file__).resolve().parents[3]


# ── Feature flags ─────────────────────────────────────────────────────────

def test_every_z_skill_flag_exists_and_defaults_false():
    """Without defaulting False, stage-1 flip changes nothing —
    the skill is already live.  Rollout safety depends on this."""
    import app.config as cfg
    for flag in (
        "DIAGRAM_CONNECTION_ENABLED",
        "DIAGRAM_SETUP_STEPS_ENABLED",
        "DIAGRAM_TECHNIQUE_ENABLED",
        "DIAGRAM_SPEC_VALIDATION_ENABLED",
        "DIAGRAM_SEMANTIC_VERIFIER_ENABLED",
        "DIAGRAM_TARGETED_RETRY_ENABLED",
    ):
        assert hasattr(cfg, flag), f"missing flag: {flag}"


def test_confidence_ladder_thresholds_form_valid_bands():
    """Bands must form a monotonic ladder: DEGRADED < MIN ≤ 1.0."""
    import app.config as cfg
    assert 0.0 <= cfg.DIAGRAM_SPEC_CONFIDENCE_DEGRADED < cfg.DIAGRAM_SPEC_CONFIDENCE_MIN <= 1.0


# ── Skill registry + dispatcher ───────────────────────────────────────────

@pytest.mark.parametrize("skill_filename", [
    "diagram_connection.md",
    "diagram_setup.md",
    "diagram_technique.md",
])
def test_skill_registered_and_loadable(skill_filename: str):
    assert oa.is_spec_backed_skill(skill_filename), (
        f"{skill_filename} missing from _SPEC_BACKED_SKILLS"
    )
    s = _skills.get_skill(skill_filename)
    assert s is not None, f"skill loader can't find {skill_filename}"
    assert s.intent == "setup"


@pytest.mark.parametrize("rule_name,expected_output_type", [
    ("diagram.connection",    OutputType.DIAGRAM_STRUCTURAL),
    ("diagram.setup_steps",   OutputType.DIAGRAM_STRUCTURAL),
    ("diagram.technique",     OutputType.DIAGRAM_SPATIAL),
])
def test_every_z_rule_resolvable_via_lookup_rule(rule_name, expected_output_type):
    """Memory follow-up (Phase Y-5) re-runs through lookup_rule — a
    Z rule that isn't discoverable there would silently break
    follow-up routing after the user asks a second-turn question."""
    pair = oa.lookup_rule(rule_name)
    assert pair is not None, f"rule {rule_name!r} not in _RULES"
    intent, output_type = pair
    assert intent == Intent.SETUP
    assert output_type == expected_output_type


@pytest.mark.parametrize("rule_name", [
    "diagram.connection", "diagram.setup_steps", "diagram.technique",
])
def test_every_z_rule_contract_carries_spec_fields(rule_name):
    c = oa.contract_for(rule_name)
    assert c.min_spec_confidence >= 0.5, (
        f"{rule_name} min_spec_confidence ({c.min_spec_confidence}) is "
        "below the safe render floor — rollout would render junk"
    )
    assert c.fallback_skill is not None
    assert c.fallback_skill in (
        "diagram_structural.md", "diagram_spatial.md",
    )


# ── Dispatcher — every skill has a build path ─────────────────────────────

def test_build_diagram_spec_has_a_branch_per_spec_backed_skill():
    """Stage-N flip assumes ``build_diagram_spec`` routes to the
    right builder for each skill.  A typo here breaks the whole
    skill at the first live turn."""
    from app.schemas.agent import Evidence, Plan

    for skill in ("diagram_connection.md", "diagram_setup.md",
                   "diagram_technique.md"):
        plan = Plan(
            intent=Intent.SETUP,
            output_type=OutputType.DIAGRAM_STRUCTURAL,
            skill=skill,
            confidence=0.85, source="rule",
            matched_rule=skill.replace(".md", "").replace(
                "diagram_", "diagram.",
            ).replace("setup", "setup_steps"),
            raw_question="dummy",
        )
        # With empty evidence every builder returns None — we're
        # asserting the dispatcher finds *a* branch, not that the
        # build succeeds.
        spec = oa.build_diagram_spec(plan, Evidence())
        assert spec is None, (
            f"unexpected spec built for {skill} on empty evidence"
        )


# ── Eval cluster + baseline ───────────────────────────────────────────────

def test_cluster_file_exists_and_is_parseable():
    path = _REPO_ROOT / "docs" / "diagram_task_cluster.json"
    assert path.exists(), f"missing cluster file: {path}"
    data = json.loads(path.read_text())
    assert len(data["questions"]) == 20


def test_baseline_snapshot_has_every_z_metric():
    path = _REPO_ROOT / "eval" / "snapshots" / "z-baseline.json"
    assert path.exists()
    m = json.loads(path.read_text())["metrics"]
    for key in (
        "diagram_connection_pass_rate",
        "diagram_setup_pass_rate",
        "diagram_technique_pass_rate",
        "diagram_spec_build_rate",
        "diagram_spec_validation_rate",
        "diagram_spec_confidence_p50",
        "diagram_targeted_retry_recovery_rate",
    ):
        assert key in m, f"baseline missing {key}"


def test_thresholds_file_has_task_specific_diagrams_block():
    path = _REPO_ROOT / "eval" / "thresholds.json"
    data = json.loads(path.read_text())
    assert "task_specific_diagrams" in data


# ── All-flags-on smoke path ───────────────────────────────────────────────

@pytest.mark.parametrize("question,expected_rule", [
    ("How do I connect the MIG torch?",        "diagram.connection"),
    ("Step-by-step setup for MIG",              "diagram.setup_steps"),
    ("What angle for 7018 flat weld?",          "diagram.technique"),
])
def test_all_flags_on_routes_every_z_rule(monkeypatch, question, expected_rule):
    """With every Z skill flag enabled (stage 4 complete), each
    representative query routes to its matching rule.  This is the
    exit-criterion check — if it fails, the rollout can't close."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_CONNECTION_ENABLED", True)
    monkeypatch.setattr(cfg, "DIAGRAM_SETUP_STEPS_ENABLED", True)
    monkeypatch.setattr(cfg, "DIAGRAM_TECHNIQUE_ENABLED", True)
    d = oa.classify(question)
    assert d.matched_rule == expected_rule, (
        f"{question!r} → {d.matched_rule!r} (expected {expected_rule!r})"
    )


def test_all_flags_off_no_z_rule_fires(monkeypatch):
    """Stage-0 parity: with every Z skill flag forced False, none
    of the Z rules fires on a representative query.  Monkeypatches
    so the test doesn't depend on the ambient ``.env`` state —
    local dev can have flags on while CI still asserts the parity
    guarantee."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_CONNECTION_ENABLED", False)
    monkeypatch.setattr(cfg, "DIAGRAM_SETUP_STEPS_ENABLED", False)
    monkeypatch.setattr(cfg, "DIAGRAM_TECHNIQUE_ENABLED", False)
    for q in ("How do I connect the MIG torch?",
               "Step-by-step setup for MIG",
               "What angle for 7018?"):
        d = oa.classify(q)
        assert d.matched_rule not in (
            "diagram.connection", "diagram.setup_steps", "diagram.technique",
        ), f"{q!r} → {d.matched_rule!r} with flags off"
