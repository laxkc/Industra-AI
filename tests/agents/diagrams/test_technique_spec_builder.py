"""Phase Z-10 — technique extractor + spec builder + planner rule + skill.

Golden coverage for the three parallel paths:

  * **numeric** — angle / travel_speed extracted via regex pattern
    + chunk-anchor agreement;
  * **direction** — push / drag / uphill / downhill via vocabulary
    + chunk anchor;
  * **motion** — weave / stringer / oscillate via vocabulary +
    chunk anchor.

The key v2 win: spec passes when ANY of the three fires, so
"push vs drag" (no numeric) and "weave or stringer" (no numeric)
both produce valid specs.  v1's numeric-only path rejected both.
"""

from __future__ import annotations

import pytest

from app.agents import output_agent as oa
from app.agents._extractors.technique import (
    extract_technique_direction,
    extract_technique_motion,
    extract_technique_numerics,
    extract_technique_signals,
)
from app.schemas.agent import Evidence, EvidenceChunk, Intent, OutputType


def _chunk(chunk_id: str, page: int, text: str,
           section: str = "Technique") -> EvidenceChunk:
    return EvidenceChunk(
        chunk_id=chunk_id, chunk_type="text", page_number=page,
        section_heading=section, text=text, rrf_score=0.5,
    )


# ── Extractor: numeric path ────────────────────────────────────────────────

def test_extract_angle_in_degrees():
    chunks = [_chunk("c1", 30, "Hold the torch at 15 degrees for Stick welding.")]
    records = extract_technique_numerics("What angle for 7018?", chunks)
    assert any(r["quantity"] == "angle" and r["value"] == 15.0 for r in records)


def test_extract_angle_degree_sign():
    chunks = [_chunk("c1", 30, "Travel with the torch at 15° angle.")]
    records = extract_technique_numerics("Angle for flat weld?", chunks)
    assert any(r["quantity"] == "angle" and r["value"] == 15.0 for r in records)


def test_extract_travel_speed_in_ipm():
    chunks = [_chunk("c1", 30, "Travel speed of 12 ipm for MIG on 3/16 in steel.")]
    records = extract_technique_numerics("Travel speed for MIG?", chunks)
    assert any(r["quantity"] == "travel_speed" and r["value"] == 12.0 for r in records)


def test_numeric_question_plus_chunk_agreement_lifts_confidence():
    chunks = [_chunk("c1", 30, "Hold at 15 degrees for flat weld.")]
    records = extract_technique_numerics("What angle? 15 degrees?", chunks)
    angle = next(r for r in records if r["quantity"] == "angle")
    assert angle["confidence"] > 0.9


# ── Extractor: direction path ──────────────────────────────────────────────

def test_extract_direction_push_from_question_alone():
    cf = extract_technique_direction("Push or drag for TIG?", chunks=[])
    # Keyword layer fires on both "push" and "drag" — best confidence
    # wins; either canonical is acceptable.
    assert cf is not None
    assert cf.value in ("push", "drag")


def test_extract_direction_anchored_in_chunk():
    chunks = [_chunk("c1", 31,
                     "Use a forehand technique (push) on thin aluminum.")]
    cf = extract_technique_direction("Push or drag for aluminum?", chunks)
    assert cf is not None
    assert cf.value == "push"
    # Agreement between keyword (question) + anchor (chunk).
    assert cf.grounding_ref is not None
    assert cf.grounding_ref.chunk_id == "c1"


# ── Extractor: motion path ────────────────────────────────────────────────

def test_extract_motion_weave_from_chunk():
    chunks = [_chunk("c1", 32,
                     "Use a weave pattern when the joint requires wider coverage.")]
    cf = extract_technique_motion("Weave or stringer?", chunks)
    assert cf is not None
    assert cf.value == "weave"


def test_extract_motion_stringer_synonym():
    chunks = [_chunk("c1", 32,
                     "A stringer bead is best for vertical uphill progression.")]
    cf = extract_technique_motion("Stringer or weave?", chunks)
    assert cf is not None
    assert cf.value == "stringer"


# ── Extractor: entry point ────────────────────────────────────────────────

def test_signals_returns_all_three_paths():
    chunks = [_chunk("c1", 32,
                     "Hold at 15 degrees and push the weld using a stringer bead.")]
    signals = extract_technique_signals("Push or drag? Weave?",
                                        Evidence(chunks=chunks))
    assert len(signals["numerics"]) >= 1
    assert signals["direction"] is not None
    assert signals["motion"] is not None


# ── Builder: numeric-only ─────────────────────────────────────────────────

def test_build_spec_numeric_only():
    chunks = [_chunk("c1", 30, "Hold at 15 degrees for Stick.")]
    spec = oa.build_technique_spec("What angle for 7018?",
                                    Evidence(chunks=chunks))
    assert spec is not None
    assert spec.kind == "technique"
    assert len(spec.numerics) >= 1
    assert spec.numerics[0].value == 15.0
    assert spec.direction is None
    assert spec.motion is None


# ── Builder: direction-only (the v1-rejected case) ────────────────────────

def test_build_spec_direction_only_passes_when_anchored():
    """'Push vs drag?' with chunk anchor — v1 would reject (no
    numeric); v2 builds the spec on direction alone."""
    chunks = [_chunk("c1", 31, "Use push for thin aluminum.")]
    spec = oa.build_technique_spec("Push or drag for aluminum?",
                                    Evidence(chunks=chunks))
    assert spec is not None
    assert spec.direction is not None
    assert spec.direction.kind == "push"
    assert not spec.numerics


# ── Builder: motion-only ──────────────────────────────────────────────────

def test_build_spec_motion_only_passes_when_anchored():
    chunks = [_chunk("c1", 32, "A stringer bead for vertical uphill progression.")]
    spec = oa.build_technique_spec("Stringer or weave on vertical?",
                                    Evidence(chunks=chunks))
    assert spec is not None
    assert spec.motion is not None
    assert spec.motion.kind == "stringer"


# ── Builder: combined paths + confidence is MAX ──────────────────────────

def test_build_spec_combined_paths_fire_together():
    chunks = [_chunk("c1", 32,
                     "Hold at 15 degrees and push with a stringer bead.")]
    spec = oa.build_technique_spec("angle, push or drag, stringer or weave?",
                                    Evidence(chunks=chunks))
    assert spec is not None
    assert spec.numerics and spec.direction and spec.motion


def test_spec_confidence_is_max_not_min():
    """Numerics at pattern-strength (0.9+) should keep overall
    confidence high even when direction/motion fire with weaker
    keyword-layer signals.  v1's min-over-required would tank this."""
    chunks = [_chunk("c1", 32, "Hold at 15 degrees while using push technique.")]
    spec = oa.build_technique_spec("Angle and push?", Evidence(chunks=chunks))
    assert spec is not None
    assert spec.confidence >= 0.9


# ── Builder: negatives ────────────────────────────────────────────────────

def test_build_spec_returns_none_on_empty_evidence():
    assert oa.build_technique_spec("angle?", Evidence()) is None


def test_build_spec_returns_none_when_no_anchored_signals():
    """Question-only direction with no chunk mentioning push/drag →
    unanchored → dropped → spec is None (would fail grounding anyway)."""
    spec = oa.build_technique_spec("Push or drag?", Evidence())
    assert spec is None


# ── Builder + validator round-trip ────────────────────────────────────────

def test_built_spec_passes_validate_spec():
    chunks = [_chunk("c1", 30, "Hold at 15 degrees for Stick welding.")]
    spec = oa.build_technique_spec("What angle for 7018?",
                                    Evidence(chunks=chunks))
    assert spec is not None
    result = oa.validate_spec(spec)
    assert result.ok, f"validator rejected freshly built spec: {result.failures}"


# ── Planner rule ──────────────────────────────────────────────────────────

@pytest.fixture
def tech_flag_on(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_TECHNIQUE_ENABLED", True)


@pytest.fixture
def tech_flag_off(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_TECHNIQUE_ENABLED", False)


@pytest.mark.parametrize("question", [
    "What angle for 7018 flat weld?",
    "Travel speed for MIG?",
    "Push or drag for TIG?",
    "Weave or stringer on vertical?",
    "Torch angle for aluminum TIG?",
    "Stickout distance for flux-core?",
])
def test_technique_rule_fires_on_positive_queries(tech_flag_on, question):
    d = oa.classify(question)
    assert d.matched_rule == "diagram.technique", (
        f"expected diagram.technique, got {d.matched_rule!r} for {question!r}"
    )
    assert d.output_type == OutputType.DIAGRAM_SPATIAL


def test_technique_rule_invisible_when_flag_off(tech_flag_off):
    d = oa.classify("What angle for 7018?")
    assert d.matched_rule != "diagram.technique"


def test_contract_carries_z10_fields():
    c = oa.contract_for("diagram.technique")
    assert c.requires_data_tool is False
    assert c.requires_reasoning is True
    assert c.expected_artifact_type == OutputType.DIAGRAM_SPATIAL
    assert c.generative_grounding == "soft_with_constraints"
    assert c.min_spec_confidence == pytest.approx(0.7)
    assert c.fallback_skill == "diagram_spatial.md"


# ── Dispatcher + skill ────────────────────────────────────────────────────

def test_technique_skill_registered():
    assert oa.is_spec_backed_skill("diagram_technique.md")


def test_dispatcher_routes_technique_skill():
    from app.schemas.agent import Plan
    chunks = [_chunk("c1", 30, "Hold at 15 degrees for Stick welding.")]
    plan = Plan(
        intent=Intent.SETUP,
        output_type=OutputType.DIAGRAM_SPATIAL,
        skill="diagram_technique.md",
        confidence=0.85, source="rule",
        matched_rule="diagram.technique",
        raw_question="What angle for 7018?",
    )
    spec = oa.build_diagram_spec(plan, Evidence(chunks=chunks))
    assert spec is not None
    assert spec.kind == "technique"


def test_technique_skill_loads_with_expected_frontmatter():
    from app.agents import _skills
    s = _skills.get_skill("diagram_technique.md")
    assert s is not None
    assert s.intent == "setup"
    assert s.preferred_output == "diagram_spatial"
    assert s.token_cap == 700


def test_technique_skill_frontmatter_matches_contract():
    from pathlib import Path
    raw = (Path(__file__).resolve().parents[3]
           / "app" / "skills" / "diagram_technique.md").read_text()
    c = oa.contract_for("diagram.technique")
    for line in raw.splitlines():
        if line.startswith("min_spec_confidence:"):
            assert float(line.split(":", 1)[1].strip()) == c.min_spec_confidence
        if line.startswith("fallback_skill:"):
            assert line.split(":", 1)[1].strip() == c.fallback_skill
