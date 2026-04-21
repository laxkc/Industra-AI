"""Phase Z-6 — responder confidence ladder.

Exercises the new pre-Claude dispatch:

  * confidence ≥ 0.7 → spec injected, non-degraded, Response.spec set;
  * 0.4 ≤ conf < 0.7 → spec injected, degraded=True;
  * conf < 0.4       → spec dropped, fallback skill loaded;
  * spec None        → fallback skill loaded;
  * validation fails → fallback skill loaded (when flag on);
  * non-spec-backed skill → pre-Z behaviour (no spec touch).

The fake Claude client echoes a valid tool_use dict and captures
the user prompt so we can assert the SPEC block is present only
when expected.
"""

from __future__ import annotations

import json

import pytest

from app.agents import responder as _resp
from app.schemas.agent import (
    Evidence, EvidenceChunk, EvidenceDataHit, Intent, OutputType, Plan,
)


def _chunk(chunk_id: str, page: int, text: str) -> EvidenceChunk:
    return EvidenceChunk(
        chunk_id=chunk_id, chunk_type="text", page_number=page,
        section_heading="Polarity Setup", text=text, rrf_score=0.5,
    )


def _polarity_hit(process: str, polarity: str, page: int) -> EvidenceDataHit:
    return EvidenceDataHit(
        tool="lookup_polarity",
        payload={
            "process": process, "polarity": polarity,
            "electrode_socket": "positive",
            "ground_clamp_socket": "negative",
        },
        source_pages=[page], source_sections=["Polarity"],
        data_file="polarity_matrix.json", data_version=1,
    )


def _connection_plan(question: str = "How do I connect the MIG torch?") -> Plan:
    return Plan(
        intent=Intent.SETUP,
        output_type=OutputType.DIAGRAM_STRUCTURAL,
        skill="diagram_connection.md",
        confidence=0.85, source="rule",
        matched_rule="diagram.connection",
        raw_question=question,
        requires_data_tool=True,
        required_tool_names=["lookup_polarity"],
        expected_artifact_type=OutputType.DIAGRAM_STRUCTURAL,
        generative_grounding="hard",
    )


def _evidence_for_mig() -> Evidence:
    return Evidence(
        chunks=[_chunk("c1", 14, "MIG welding — electrode positive wiring.")],
        data_hits=[_polarity_hit("MIG", "DCEP", page=14)],
    )


_VALID_TOOL_INPUT = {
    "answer_text": "Wire DCEP for MIG — electrode socket positive.",
    "citations": [{"page": 14, "section": "Polarity"}],
    "artifact_payload": (
        "graph LR; m[Welder] -->|electrode (DCEP)| t[Torch]; "
        "m -->|ground clamp| w[Workpiece]"
    ),
    "safety_notes": [],
    "confidence_band": "high",
    "unresolved": [],
}


# ── High-confidence band — spec injected, non-degraded ─────────────────────

def test_high_confidence_spec_injected_and_not_degraded(fake_llm):
    fc = fake_llm(_VALID_TOOL_INPUT)
    resp = _resp.respond(_connection_plan(), _evidence_for_mig())

    # Spec attached to the Response.
    assert resp.diagram_spec is not None
    assert resp.diagram_spec.kind == "connection"
    assert resp.degraded is False

    # Claude received a SPEC block.
    _system, user, _tool, _kw = fc.calls[-1]
    assert "SPEC (authoritative" in user
    assert "\"kind\": \"connection\"" in user


# ── Degraded band — spec still injected but flag set ───────────────────────

def test_degraded_band_renders_with_spec_and_flags_degraded(
    fake_llm, monkeypatch,
):
    """Confidence band [0.4, 0.7).  Raise the contract's
    ``min_spec_confidence`` so the Z-4 spec (conf ≈ 0.75) lands in
    the degraded band for this test; the responder's config floor
    only applies when the contract doesn't set one explicitly."""
    from app.agents import output_agent as _oa
    new_contract = _oa._RULE_CONTRACTS["diagram.connection"].__class__(
        requires_data_tool=True,
        required_tool_names=["lookup_polarity"],
        requires_reasoning=False,
        expected_artifact_type=_oa._RULE_CONTRACTS["diagram.connection"].expected_artifact_type,
        generative_grounding="hard",
        min_spec_confidence=0.95,       # raised to force degraded
        fallback_skill="diagram_structural.md",
    )
    monkeypatch.setitem(_oa._RULE_CONTRACTS, "diagram.connection", new_contract)

    fc = fake_llm(_VALID_TOOL_INPUT)
    resp = _resp.respond(_connection_plan(), _evidence_for_mig())
    assert resp.diagram_spec is not None
    assert resp.degraded is True

    _system, user, *_ = fc.calls[-1]
    assert "SPEC (authoritative" in user


# ── Sub-floor band — spec dropped, fallback skill loaded ───────────────────

def test_below_floor_falls_through_to_fallback_skill(fake_llm, monkeypatch):
    """Force confidence below DIAGRAM_SPEC_CONFIDENCE_DEGRADED so the
    fallback_skill (diagram_structural.md) takes over."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_SPEC_CONFIDENCE_DEGRADED", 0.99)

    fc = fake_llm(_VALID_TOOL_INPUT)
    resp = _resp.respond(_connection_plan(), _evidence_for_mig())
    # Spec dropped — Response.diagram_spec stays None.
    assert resp.diagram_spec is None
    assert resp.degraded is False

    _system, user, *_ = fc.calls[-1]
    # No SPEC block in the prompt.
    assert "SPEC (authoritative" not in user


# ── Spec is None — fallback skill loaded ───────────────────────────────────

def test_no_spec_built_falls_through_to_fallback_skill(fake_llm):
    """Evidence has no lookup_polarity hit → builder returns None →
    responder loads the fallback skill and renders generically."""
    fc = fake_llm(_VALID_TOOL_INPUT)
    empty_ev = Evidence(
        chunks=[_chunk("c1", 10, "Generic welding commentary.")],
        data_hits=[],
    )
    resp = _resp.respond(_connection_plan(), empty_ev)
    assert resp.diagram_spec is None
    assert resp.degraded is False

    _system, user, *_ = fc.calls[-1]
    assert "SPEC (authoritative" not in user


# ── Validation gate — flag on, spec fails validation ───────────────────────

def test_tool_anchored_spec_passes_validation_even_on_page_mismatch(
    fake_llm, monkeypatch,
):
    """Tool-anchored refs (``ref.tool`` set, e.g. ``lookup_polarity``)
    bypass the page-presence grounding check — the tool hit is an
    authoritative anchor even when its ``source_pages`` differ from
    what retrieval independently pulled.  Without this bypass, every
    real-world connection query fails validation because the
    polarity_matrix row cites its canonical source page while
    retrieval pulls neighbouring context pages."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_SPEC_VALIDATION_ENABLED", True)

    fc = fake_llm(_VALID_TOOL_INPUT)
    # Mirror the live production case: data hit cites a different
    # page than retrieval's chunks.  Used to fail grounding; now
    # accepted because the ref is tool-anchored.
    bad_ev = Evidence(
        chunks=[_chunk("c1", 14, "MIG welding.")],
        data_hits=[_polarity_hit("MIG", "DCEP", page=99)],
    )
    resp = _resp.respond(_connection_plan(), bad_ev)
    # Spec now survives validation and reaches the renderer.
    assert resp.diagram_spec is not None
    assert resp.diagram_spec.kind == "connection"

    _system, user, *_ = fc.calls[-1]
    assert "SPEC (authoritative" in user


def test_validation_failure_ignored_when_flag_off(fake_llm, monkeypatch):
    """With DIAGRAM_SPEC_VALIDATION_ENABLED off, we trust the spec
    as-is.  The mismatched-page spec renders anyway because the
    confidence gate doesn't depend on validate_spec()."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_SPEC_VALIDATION_ENABLED", False)

    fc = fake_llm(_VALID_TOOL_INPUT)
    bad_ev = Evidence(
        chunks=[_chunk("c1", 14, "MIG welding.")],
        data_hits=[_polarity_hit("MIG", "DCEP", page=99)],
    )
    resp = _resp.respond(_connection_plan(), bad_ev)
    # Confidence is high (0.9+); spec should render with no validation
    # interference.
    assert resp.diagram_spec is not None


# ── Non-spec-backed skill — pre-Z behaviour unchanged ──────────────────────

def test_non_spec_skill_untouched_by_z6(fake_llm):
    """A duty_cycle plan does NOT trigger the spec ladder — pre-Z
    responder behaviour must be bit-identical for every existing skill."""
    fc = fake_llm(_VALID_TOOL_INPUT)
    plan = Plan(
        intent=Intent.DUTY_CYCLE, output_type=OutputType.CALCULATOR,
        skill="duty_cycle.md", confidence=0.85, source="rule",
        matched_rule="duty_cycle.math",
        raw_question="Duty cycle at 200 A on MIG?",
        expected_artifact_type=OutputType.CALCULATOR,
    )
    resp = _resp.respond(plan, _evidence_for_mig())
    assert resp.diagram_spec is None
    assert resp.degraded is False

    _system, user, *_ = fc.calls[-1]
    assert "SPEC (authoritative" not in user


# ── _render_spec_directive helper ──────────────────────────────────────────

def test_render_spec_directive_prepends_json_block():
    from app.schemas.diagram_spec import (
        ConnectionSpec, ComponentNode, Connection, GroundingRef,
    )
    ref = GroundingRef(chunk_id="c1", page=14)
    spec = ConnectionSpec(
        title="MIG connection", confidence=0.9,
        components=[
            ComponentNode(id="m", label="Welder", kind="machine",
                          label_conf=0.9, label_ref=ref),
        ],
        connections=[
            Connection(from_id="m", to_id="m", label="x", ref=ref),
        ],
    )
    out = _resp._render_spec_directive(spec, "EVIDENCE BLOCK\n---\nchunks")
    assert out.startswith("SPEC (authoritative")
    assert "EVIDENCE BLOCK" in out
    # JSON round-trips inside the block.
    body = out.split("```json\n", 1)[1].split("\n```", 1)[0]
    payload = json.loads(body)
    assert payload["kind"] == "connection"


def test_render_spec_directive_is_defensive_on_bad_input():
    class _NoDump:
        pass
    # Should not raise; return base message unchanged.
    out = _resp._render_spec_directive(_NoDump(), "base")
    assert out == "base"
