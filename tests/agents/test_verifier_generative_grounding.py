"""Phase W-11 — three-tier generative-artifact grounding.

Pins three behaviours:

1. **Hard tier** (``diagram_structural`` / ``polarity.diagram``):
   every Mermaid label in the artifact must appear verbatim in
   retrieval evidence or a ``data_hit`` payload.  First miss →
   REDO with reason ``component_not_grounded:<label>``.

2. **Soft-with-constraints tier** (``diagram_spatial``):
   labels softly grounded; numeric-with-unit values in SVG
   ``<text>`` elements must match evidence verbatim *when evidence
   provides numerics*.  When evidence has no numerics, the check
   passes (LLM prior allowed to fill the gap).  First mismatched
   verbatim → REDO with reason ``geometric_value_not_grounded:<value>``.

3. **Soft / n/a tiers**: no enforcement — flowchart and non-
   generative turns keep the existing grounding rule only.

Plus decision-precedence and redo-hint copy verification.
"""

from __future__ import annotations

import pytest

from app.agents import verifier_agent as ver
from app.schemas.agent import (
    Citation,
    Evidence,
    EvidenceChunk,
    EvidenceDataHit,
    Intent,
    OutputType,
    Plan,
    Response,
    VerdictAction,
)


# ── Helpers ─────────────────────────────────────────────────────────────────

def _chunks(text: str = "Power Source feeds Wire Feeder which feeds Gun. Workpiece grounding via clamp.") -> list[EvidenceChunk]:
    return [
        EvidenceChunk(
            chunk_id="c1", chunk_type="text", page_number=7,
            section_heading="Layout", text=text, rrf_score=0.2,
        ),
        EvidenceChunk(
            chunk_id="c2", chunk_type="text", page_number=8,
            section_heading="Wiring", text="Ground Clamp returns current to Power Source.", rrf_score=0.18,
        ),
        EvidenceChunk(
            chunk_id="c3", chunk_type="text", page_number=9,
            section_heading="Wiring", text="Gun carries shielding gas and wire.", rrf_score=0.15,
        ),
    ]


def _mk_plan(
    expected: OutputType = OutputType.DIAGRAM_STRUCTURAL,
    *,
    tier: str = "hard",
) -> Plan:
    return Plan(
        intent=Intent.SETUP,
        output_type=expected,
        skill="diagram_structural.md",
        confidence=0.85,
        expected_artifact_type=expected,
        generative_grounding=tier,
        requires_reasoning=True,
    )


def _mk_response(content: str) -> Response:
    # The verifier's shape check for string-variant subtypes
    # (flowchart / diagram_structural / diagram_spatial) rejects
    # ``{"content": "..."}`` wrapping — by the time the verifier
    # runs, the tool-input parser has unwrapped the canonical form
    # into a bare string.  Pin the same shape here so the grounding
    # test isolates the grounding check (not the shape check).
    return Response(
        answer_text="ok",
        citations=[Citation(page=7, section="Layout")],
        artifact_payload=content,
        safety_notes=[], confidence_band="high", unresolved=[],
        skill_used="diagram_structural.md",
    )


# Phase W-12 added a structural validator that runs BEFORE the
# grounding check.  To isolate the W-11 grounding behaviour we need
# artifacts that pass W-12 (4+ components, labeled edges, ≥ 2 SVG
# primitives) so the verifier gets as far as grounding.

def _valid_structural_with_ungrounded(ungrounded_label: str) -> str:
    """Return a Mermaid source with 4 components — three grounded
    (Power Source, Wire Feeder, Gun are in the fixture chunks) plus
    one with the caller-supplied label so the grounding check has
    something specific to reject."""
    return (
        "graph LR; "
        f"UC[{ungrounded_label}]-->|feeds|PS[Power Source]-->|feeds|WF[Wire Feeder]-->|feeds|GN[Gun]"
    )


# ── Hard tier ──────────────────────────────────────────────────────────────

def test_hard_tier_passes_when_all_labels_appear_in_evidence():
    plan = _mk_plan(tier="hard")
    # 4-component mermaid (min for structural quality floor): Workpiece
    # + Power Source + Wire Feeder + Gun, every edge labeled.
    mermaid = (
        "graph LR; "
        "WP[Workpiece]-->|grounds|PS[Power Source]"
        "-->|feeds|WF[Wire Feeder]-->|feeds|GN[Gun]"
    )
    response = _mk_response(mermaid)
    ok, reason = ver._generative_grounding_check(response, plan, Evidence(chunks=_chunks(), data_hits=[]))
    assert ok is True
    assert reason == ""


def test_hard_tier_rejects_label_not_in_evidence():
    plan = _mk_plan(tier="hard")
    # "Unobtainium Converter" isn't in evidence — LLM hallucination.
    response = _mk_response(_valid_structural_with_ungrounded("Unobtainium Converter"))
    ok, reason = ver._generative_grounding_check(response, plan, Evidence(chunks=_chunks(), data_hits=[]))
    assert ok is False
    assert reason == "component_not_grounded:Unobtainium Converter"


def test_hard_tier_reports_first_missing_deterministic():
    """When multiple labels are missing, report the first in the
    Mermaid source so the tag is stable across retries."""
    plan = _mk_plan(tier="hard")
    # 4 nodes: Alpha Fabricator first, Beta Transducer second — both
    # ungrounded; Workpiece + Gun grounded.
    mermaid = (
        "graph LR; "
        "A[Alpha Fabricator]-->|connects|B[Beta Transducer]"
        "-->|feeds|WP[Workpiece]-->|grounds|GN[Gun]"
    )
    response = _mk_response(mermaid)
    ok, reason = ver._generative_grounding_check(response, plan, Evidence(chunks=_chunks(), data_hits=[]))
    assert ok is False
    assert reason == "component_not_grounded:Alpha Fabricator"


def test_hard_tier_accepts_labels_from_data_hit_payloads():
    """Grounding corpus includes data_hit payload strings.  A label
    that only appears in a lookup_polarity payload is still grounded."""
    plan = _mk_plan(tier="hard")
    # 4 nodes all drawn from the data_hit payload below.
    mermaid = (
        "graph LR; "
        "PS[Power Source]-->|DCEP|GN[Gun]"
        "-->|arc to|WP[Workpiece]-->|returns via|GC[Ground Clamp]"
    )
    response = _mk_response(mermaid)
    evidence = Evidence(
        chunks=[],  # intentionally empty; all grounding via data_hit
        data_hits=[EvidenceDataHit(
            tool="lookup_polarity",
            payload={
                "process": "MIG",
                "electrode": "Power Source DCEP to Gun",
                "ground": "Ground Clamp on Workpiece",
            },
            source_pages=[7], source_sections=["Wiring"],
        )],
    )
    ok, reason = ver._generative_grounding_check(response, plan, evidence)
    assert ok is True


def test_hard_tier_accepts_short_labels_without_probing():
    """Labels ≤ 2 chars (e.g. single letters used as ids) are skipped
    — they false-positive too often against arbitrary evidence text."""
    plan = _mk_plan(tier="hard")
    mermaid = "graph LR; A[A]-->|to|B[B]-->|to|C[C]-->|to|D[D]"
    response = _mk_response(mermaid)
    ok, _ = ver._generative_grounding_check(response, plan, Evidence(chunks=_chunks(), data_hits=[]))
    assert ok is True


# ── Soft-with-constraints tier ─────────────────────────────────────────────

def _spatial_svg(body: str) -> str:
    # Include ≥ 2 primitives (line + rect) so W-12's structural
    # validator passes; W-11's grounding check runs on top.
    preamble = "<line x1='0' y1='250' x2='400' y2='250' stroke='black'/>"
    preamble += "<rect x='10' y='10' width='20' height='20' fill='gray'/>"
    return f"<svg viewBox='0 0 400 300'>{preamble}{body}</svg>"


def test_soft_tier_passes_when_evidence_has_no_numerics():
    """If evidence doesn't mention angles / distances, the spatial
    diagram's LLM-supplied figures are acceptable — confidence band
    drops elsewhere; grounding check passes."""
    plan = _mk_plan(OutputType.DIAGRAM_SPATIAL, tier="soft_with_constraints")
    svg = _spatial_svg("<text>15° push angle</text><text>gun</text>")
    response = _mk_response(svg)
    # Evidence contains no numeric-with-unit tokens.
    pure_vocab = [
        EvidenceChunk(
            chunk_id="c1", chunk_type="text", page_number=7,
            section_heading="Technique",
            text="Hold the gun at a push angle for cleaner weld appearance.",
            rrf_score=0.2,
        ),
    ]
    ok, reason = ver._generative_grounding_check(
        response, plan, Evidence(chunks=pure_vocab, data_hits=[]),
    )
    assert ok is True
    assert reason == ""


def test_soft_tier_rejects_numeric_not_in_evidence_when_evidence_has_numerics():
    """Evidence mentions 20°; SVG labels 30° — mismatch."""
    plan = _mk_plan(OutputType.DIAGRAM_SPATIAL, tier="soft_with_constraints")
    svg = _spatial_svg("<text>30° push angle</text>")
    response = _mk_response(svg)
    evidence = Evidence(
        chunks=[EvidenceChunk(
            chunk_id="c1", chunk_type="text", page_number=7,
            section_heading="Technique",
            text="Hold the gun at a 20° push angle for MIG.",
            rrf_score=0.2,
        )],
        data_hits=[],
    )
    ok, reason = ver._generative_grounding_check(response, plan, evidence)
    assert ok is False
    assert reason.startswith("geometric_value_not_grounded:")
    assert "30°" in reason


def test_soft_tier_passes_when_numeric_matches_evidence_verbatim():
    plan = _mk_plan(OutputType.DIAGRAM_SPATIAL, tier="soft_with_constraints")
    svg = _spatial_svg("<text>15° push angle</text>")
    response = _mk_response(svg)
    evidence = Evidence(
        chunks=[EvidenceChunk(
            chunk_id="c1", chunk_type="text", page_number=7,
            section_heading="Technique",
            text="MIG technique: hold the gun at 15° push angle, 1/2 in stickout.",
            rrf_score=0.2,
        )],
        data_hits=[],
    )
    ok, reason = ver._generative_grounding_check(response, plan, evidence)
    assert ok is True


# ── Soft / n/a tiers: no enforcement ──────────────────────────────────────

def test_soft_tier_is_passthrough():
    plan = _mk_plan(OutputType.FLOWCHART, tier="soft")
    # Bogus artifact that would fail hard-tier — soft must not fail.
    response = _mk_response("flowchart TD; A[Nonexistent Component]-->B[Also Nonexistent]")
    ok, reason = ver._generative_grounding_check(response, plan, Evidence(chunks=_chunks(), data_hits=[]))
    assert ok is True
    assert reason == ""


def test_na_tier_is_passthrough():
    plan = _mk_plan(OutputType.TEXT, tier="n/a")
    response = _mk_response("any content")
    ok, _ = ver._generative_grounding_check(response, plan, Evidence())
    assert ok is True


def test_unknown_tier_fails_open():
    """A typo / new tier name must not brick the pipeline — return OK
    and log the drift."""
    plan = _mk_plan(OutputType.DIAGRAM_STRUCTURAL, tier="hypothetical_new_tier")
    response = _mk_response("graph LR; UNKNOWN[Unknown Thing]-->X[X]")
    ok, _ = ver._generative_grounding_check(response, plan, Evidence(chunks=_chunks(), data_hits=[]))
    assert ok is True


# ── end-to-end: verify() wires the check into the verdict ──────────────────

def test_verify_redos_on_structural_grounding_miss():
    plan = _mk_plan(tier="hard")
    response = _mk_response(_valid_structural_with_ungrounded("Unknown Component"))
    evidence = Evidence(chunks=_chunks(), data_hits=[])
    v = ver.verify(response, evidence, plan, redo_attempt=0, max_redos=1)
    assert v.action == VerdictAction.REDO
    assert v.reason.startswith("component_not_grounded:")


def test_verify_accepts_after_max_redos_on_grounding_miss():
    plan = _mk_plan(tier="hard")
    response = _mk_response(_valid_structural_with_ungrounded("Unknown Component"))
    evidence = Evidence(chunks=_chunks(), data_hits=[])
    v = ver.verify(response, evidence, plan, redo_attempt=1, max_redos=1)
    assert v.action == VerdictAction.ACCEPT
    assert "after_max_redos" in v.reason


def test_verify_precedence_shape_beats_grounding():
    """Decision precedence: a shape mismatch (earlier in the chain)
    wins over a grounding miss.  Both could fail, but the verifier
    reports the earliest one so the responder fixes the right thing
    on the retry."""
    # Shape-mismatching payload (dict where string is expected) AND
    # contains an ungrounded label — shape check fires first.
    plan = _mk_plan(tier="hard")
    response = Response(
        answer_text="ok",
        citations=[Citation(page=7, section="Layout")],
        # This payload violates shape (for the structural subtype the
        # shape contract is string, not wrapped dict with non-content
        # keys).  Use a non-string payload to force the shape-check to
        # reject before grounding runs.
        artifact_payload=12345,  # int — shape check rejects
        safety_notes=[], confidence_band="high", unresolved=[],
        skill_used="diagram_structural.md",
    )
    evidence = Evidence(chunks=_chunks(), data_hits=[])
    v = ver.verify(response, evidence, plan, redo_attempt=0, max_redos=1)
    assert v.action == VerdictAction.REDO
    # Shape reason wins — not grounding.
    assert v.reason.startswith("artifact_shape_mismatch") or v.reason.startswith("artifact_missing")


# ── build_redo_hint copy ───────────────────────────────────────────────────

def test_redo_hint_mentions_ungrounded_component_name():
    plan = _mk_plan(tier="hard")
    response = _mk_response(_valid_structural_with_ungrounded("Unobtainium Converter"))
    evidence = Evidence(chunks=_chunks(), data_hits=[])
    v = ver.verify(response, evidence, plan, redo_attempt=0, max_redos=1)
    hint = ver.build_redo_hint(v)
    assert "Unobtainium Converter" in hint
    assert "CHUNKS" in hint or "DATA_HITS" in hint


def test_redo_hint_mentions_ungrounded_geometric_value():
    plan = _mk_plan(OutputType.DIAGRAM_SPATIAL, tier="soft_with_constraints")
    response = _mk_response(_spatial_svg("<text>30° push angle</text>"))
    evidence = Evidence(
        chunks=[EvidenceChunk(
            chunk_id="c1", chunk_type="text", page_number=7,
            section_heading="Technique",
            text="Hold the gun at a 20° push angle.",
            rrf_score=0.2,
        )],
        data_hits=[],
    )
    v = ver.verify(response, evidence, plan, redo_attempt=0, max_redos=1)
    hint = ver.build_redo_hint(v)
    assert "30°" in hint


# ── Planner contract propagation ───────────────────────────────────────────

def test_planner_propagates_hard_tier_to_plan():
    from app.agents import planner as pl
    plan = pl.plan_query("How is the wire feeder connected to the power source?")
    assert plan.generative_grounding == "hard"


def test_planner_propagates_soft_with_constraints_tier_to_plan():
    from app.agents import planner as pl
    plan = pl.plan_query("How should I hold the gun for a vertical weld?")
    assert plan.generative_grounding == "soft_with_constraints"


def test_planner_propagates_na_for_non_generative_plans():
    from app.agents import planner as pl
    plan = pl.plan_query("What is the MIG duty cycle at 200 A on 240 VAC?")
    assert plan.generative_grounding == "n/a"
