"""Phase Z-9 — setup extractor + spec builder + planner rule + skill.

End-to-end golden coverage for the ordered-steps path:

  * extractor: enumerated markers, ordinal leaders, dedupe,
    renumbering, ≤ 8 step cap;
  * builder: assembles a SetupSpec that passes validate_spec();
  * planner rule: fires on cue + flag-gated;
  * skill markdown: loads with v2 frontmatter.
"""

from __future__ import annotations

import pytest

from app.agents import output_agent as oa
from app.agents._extractors.setup import (
    extract_setup_signals, extract_setup_steps,
)
from app.schemas.agent import Evidence, EvidenceChunk, Intent, OutputType


def _chunk(chunk_id: str, page: int, text: str,
           section: str = "Setup") -> EvidenceChunk:
    return EvidenceChunk(
        chunk_id=chunk_id, chunk_type="text", page_number=page,
        section_heading=section, text=text, rrf_score=0.5,
    )


# ── Extractor ──────────────────────────────────────────────────────────────

def test_extract_enumerated_step_markers():
    chunks = [_chunk("c1", 10, (
        "Step 1 Plug the welder into a grounded outlet. "
        "Step 2 Attach the ground clamp to the workpiece. "
        "Step 3 Select DCEP polarity on the front panel."
    ))]
    steps = extract_setup_steps(chunks)
    assert len(steps) == 3
    assert steps[0][0] == 1
    assert "Plug" in steps[0][1]
    assert steps[1][0] == 2
    assert steps[2][0] == 3


def test_extract_numeric_period_markers():
    """'1. Foo  2. Bar  3. Baz' should parse as 3 steps."""
    chunks = [_chunk("c1", 11, (
        "Getting started:\n"
        "1. Plug welder into outlet.\n"
        "2. Attach ground clamp.\n"
        "3. Select polarity."
    ))]
    steps = extract_setup_steps(chunks)
    assert len(steps) == 3
    assert all(n == i + 1 for i, (n, *_rest) in enumerate(steps))


def test_extract_ordinal_leaders_when_no_enumerated_markers():
    chunks = [_chunk("c1", 12, (
        "First, plug the welder into a grounded outlet. "
        "Next, attach the ground clamp to the workpiece. "
        "Finally, select DCEP polarity on the front panel."
    ))]
    steps = extract_setup_steps(chunks)
    # At least 3 ordinal steps detected.
    assert len(steps) >= 3
    labels = [s[1].lower() for s in steps]
    assert any("plug" in l for l in labels)
    assert any("ground" in l for l in labels)


def test_extract_caps_at_eight_steps():
    """Spec schema forbids > 8 steps; extractor truncates."""
    many_steps = " ".join(
        f"Step {i} Do thing number {i}." for i in range(1, 15)
    )
    chunks = [_chunk("c1", 10, many_steps)]
    steps = extract_setup_steps(chunks)
    assert len(steps) == 8
    # Renumbered to contiguous 1..8.
    assert [s[0] for s in steps] == list(range(1, 9))


def test_extract_trims_long_labels_to_eight_words():
    chunks = [_chunk("c1", 10, (
        "Step 1 Do this very long and extremely wordy instruction that goes on forever."
    ))]
    steps = extract_setup_steps(chunks)
    assert len(steps) == 1
    assert len(steps[0][1].split()) <= 8


def test_extract_dedupes_identical_labels():
    """Same 'Step 1' in two retrieval chunks — count once."""
    chunks = [
        _chunk("c1", 10, "Step 1 Plug welder into outlet."),
        _chunk("c2", 11, "Step 1 Plug welder into outlet."),
        _chunk("c3", 12, "Step 2 Attach ground clamp."),
        _chunk("c4", 13, "Step 3 Select polarity."),
    ]
    steps = extract_setup_steps(chunks)
    assert len(steps) == 3


def test_extract_returns_empty_on_no_markers():
    chunks = [_chunk("c1", 10, "Generic welding commentary with no steps.")]
    assert extract_setup_steps(chunks) == []


# ── Builder ────────────────────────────────────────────────────────────────

def _setup_evidence() -> Evidence:
    return Evidence(
        chunks=[_chunk("c1", 10, (
            "Step 1 Plug welder into grounded outlet. "
            "Step 2 Attach ground clamp to workpiece. "
            "Step 3 Select DCEP polarity. "
            "Step 4 Set voltage for material."
        ))],
    )


def test_build_setup_spec_happy_path():
    spec = oa.build_setup_spec("Step-by-step setup for 1/8 inch MIG",
                                _setup_evidence())
    assert spec is not None
    assert spec.kind == "setup"
    assert len(spec.steps) == 4
    # Every step has a grounding ref.
    for step in spec.steps:
        assert step.ref.chunk_id is not None
    # depends_on is linear (step N → step N-1).
    assert spec.steps[0].depends_on == []
    assert spec.steps[1].depends_on == [1]
    assert spec.steps[2].depends_on == [2]
    assert spec.steps[3].depends_on == [3]


def test_build_setup_spec_returns_none_when_too_few_steps():
    ev = Evidence(chunks=[_chunk("c1", 10, "Step 1 Plug in. Step 2 Attach.")])
    spec = oa.build_setup_spec("setup steps please", ev)
    # 2 steps < 3 floor.
    assert spec is None


def test_build_setup_spec_returns_none_on_empty_evidence():
    assert oa.build_setup_spec("xx", Evidence()) is None


def test_built_setup_spec_passes_validate_spec():
    spec = oa.build_setup_spec("Step-by-step setup", _setup_evidence())
    assert spec is not None
    result = oa.validate_spec(spec)
    assert result.ok, f"validator rejected a freshly-built spec: {result.failures}"


def test_built_setup_spec_confidence_at_pattern_floor():
    """Pattern-layer extraction alone → confidence = PATTERN_CONFIDENCE
    (0.9 in Z-0a's ladder).  Above the 0.7 render threshold."""
    spec = oa.build_setup_spec("setup in order", _setup_evidence())
    assert spec is not None
    assert spec.confidence >= 0.7


# ── Planner rule ──────────────────────────────────────────────────────────

@pytest.fixture
def setup_flag_on(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_SETUP_STEPS_ENABLED", True)


@pytest.fixture
def setup_flag_off(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_SETUP_STEPS_ENABLED", False)


@pytest.mark.parametrize("question", [
    "Step-by-step setup for 1/8 inch mild steel MIG",
    "Ordered assembly for first-time TIG",
    "Sequence of setup for plasma cutting",
    "In order to set up the welder",
    "Flowchart of the setup for Stick welding",
])
def test_setup_steps_rule_fires_on_positive_queries(setup_flag_on, question):
    d = oa.classify(question)
    assert d.matched_rule == "diagram.setup_steps", (
        f"expected diagram.setup_steps, got {d.matched_rule!r} for {question!r}"
    )
    assert d.output_type == OutputType.DIAGRAM_STRUCTURAL


def test_setup_steps_rule_invisible_when_flag_off(setup_flag_off):
    d = oa.classify("Step-by-step setup for first-time TIG")
    assert d.matched_rule != "diagram.setup_steps"


def test_contract_carries_z9_fields():
    c = oa.contract_for("diagram.setup_steps")
    assert c.requires_data_tool is False
    assert c.requires_reasoning is True
    assert c.expected_artifact_type == OutputType.DIAGRAM_STRUCTURAL
    assert c.generative_grounding == "hard"
    assert c.min_spec_confidence == pytest.approx(0.7)
    assert c.fallback_skill == "diagram_structural.md"


# ── Dispatcher + skill registry ────────────────────────────────────────────

def test_setup_skill_registered_in_spec_backed_set():
    assert oa.is_spec_backed_skill("diagram_setup.md")


def test_dispatcher_routes_setup_skill():
    from app.schemas.agent import Plan

    plan = Plan(
        intent=Intent.SETUP,
        output_type=OutputType.DIAGRAM_STRUCTURAL,
        skill="diagram_setup.md",
        confidence=0.85, source="rule",
        matched_rule="diagram.setup_steps",
        raw_question="Step-by-step setup for MIG",
    )
    spec = oa.build_diagram_spec(plan, _setup_evidence())
    assert spec is not None
    assert spec.kind == "setup"


# ── Skill markdown ────────────────────────────────────────────────────────

def test_setup_skill_loads_with_expected_frontmatter():
    from app.agents import _skills
    s = _skills.get_skill("diagram_setup.md")
    assert s is not None
    assert s.intent == "setup"
    assert s.preferred_output == "diagram_structural"
    assert s.token_cap == 600
    assert s.version == 1


def test_setup_skill_frontmatter_matches_contract():
    """Drift guard — skill markdown's min_spec_confidence +
    fallback_skill must agree with the rule contract."""
    from pathlib import Path
    raw = (Path(__file__).resolve().parents[3]
           / "app" / "skills" / "diagram_setup.md").read_text()
    c = oa.contract_for("diagram.setup_steps")
    for line in raw.splitlines():
        if line.startswith("min_spec_confidence:"):
            assert float(line.split(":", 1)[1].strip()) == c.min_spec_confidence
        if line.startswith("fallback_skill:"):
            assert line.split(":", 1)[1].strip() == c.fallback_skill
