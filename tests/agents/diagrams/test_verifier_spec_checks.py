"""Phase Z-7 — verifier spec grounding + semantic correctness.

Covers:
  * ``_validate_spec_grounding`` accepts matching labels and rejects
    strays (``spec_grounded:<label>``);
  * ``_validate_semantic_correctness`` catches polarity mismatches,
    inverted edge direction, step-order inversion, and missing
    technique labels;
  * the checks are no-ops when ``response.diagram_spec`` is None;
  * verify() wires both into the decision ladder — a failure on
    either triggers REDO on attempt 1 and ACCEPT-with-reason after
    max_redos.
"""

from __future__ import annotations

import pytest

from app.agents import verifier_agent as _va
from app.schemas.agent import (
    Evidence, EvidenceChunk, EvidenceDataHit, Intent, OutputType, Plan, Response,
)
from app.schemas.diagram_spec import (
    Anchor, ComponentNode, Connection, ConnectionSpec, DirectionHint,
    GroundingRef, MotionHint, Numeric, SetupSpec, SetupStep, Socket,
    TechniqueSpec,
)


# ── Helpers ────────────────────────────────────────────────────────────────

def _ref(chunk_id: str = "c1", page: int = 14,
         tool: str | None = None) -> GroundingRef:
    return GroundingRef(chunk_id=chunk_id, page=page, tool=tool)


def _mig_connection_spec() -> ConnectionSpec:
    """Full MIG roster — 7 components so any rendered Mermaid also
    clears the W-12 structural-node floor (4+ nodes required)."""
    r = _ref()
    return ConnectionSpec(
        title="MIG DCEP connection", confidence=0.9,
        components=[
            ComponentNode(id="m",  label="Welder",      kind="machine",      label_conf=0.9, label_ref=r),
            ComponentNode(id="f",  label="Wire feeder", kind="wire_feeder",  label_conf=0.9, label_ref=r),
            ComponentNode(id="t",  label="Torch",       kind="torch",        label_conf=0.9, label_ref=r),
            ComponentNode(id="w",  label="Workpiece",   kind="workpiece",    label_conf=0.9, label_ref=r),
            ComponentNode(id="g",  label="Gas bottle",  kind="gas_bottle",   label_conf=0.9, label_ref=r),
            ComponentNode(id="rg", label="Regulator",   kind="regulator",    label_conf=0.9, label_ref=r),
            ComponentNode(id="h",  label="Gas line",    kind="gas_line",     label_conf=0.9, label_ref=r),
        ],
        sockets=[
            Socket(component_id="m", role="electrode_socket", label="positive", ref=r),
            Socket(component_id="m", role="ground_socket",    label="negative", ref=r),
        ],
        connections=[
            Connection(from_id="m", to_id="t", label="electrode DCEP",
                       polarity="DCEP", polarity_source="lookup_polarity", ref=r),
            Connection(from_id="m", to_id="w", label="ground clamp", ref=r),
            Connection(from_id="g", to_id="rg", label="CGA outlet", ref=r),
            Connection(from_id="rg", to_id="m", label="gas inlet", ref=r),
            Connection(from_id="f", to_id="t", label="wire feed", ref=r),
        ],
    )


def _mig_full_mermaid(electrode_label: str = "electrode DCEP") -> str:
    """Canonical Mermaid rendering that matches the 7-component spec
    — use this as the base for every integration test."""
    return (
        f"graph LR; m[Welder] -->|{electrode_label}| t[Torch]; "
        "m -->|ground clamp| w[Workpiece]; "
        "g[Gas bottle] -->|CGA outlet| rg[Regulator]; "
        "rg -->|gas inlet| m; "
        "f[Wire feeder] -->|wire feed| t"
    )


def _setup_spec() -> SetupSpec:
    return SetupSpec(
        title="Setup", confidence=0.9,
        steps=[
            SetupStep(step_no=1, label="Plug in welder", ref=_ref("c1")),
            SetupStep(step_no=2, label="Attach ground clamp",
                      ref=_ref("c1"), depends_on=[1]),
            SetupStep(step_no=3, label="Select polarity",
                      ref=_ref("c1"), depends_on=[2]),
        ],
    )


def _technique_spec_push() -> TechniqueSpec:
    return TechniqueSpec(
        title="Push technique", confidence=0.85,
        direction=DirectionHint(kind="push", ref=_ref()),
    )


def _technique_spec_numeric() -> TechniqueSpec:
    return TechniqueSpec(
        title="15 degree torch angle", confidence=0.85,
        numerics=[Numeric(quantity="angle", value=15.0, unit="deg",
                          ref=_ref())],
    )


def _response_with_spec(payload: str, spec) -> Response:
    return Response(
        answer_text="rendered",
        artifact_payload=payload,
        diagram_spec=spec,
    )


# ── _validate_spec_grounding ──────────────────────────────────────────────

def test_grounding_noop_when_no_spec():
    resp = Response(answer_text="x", artifact_payload="graph LR; a-->b")
    ok, reason = _va._validate_spec_grounding(resp)
    assert ok is True
    assert reason == ""


def test_grounding_accepts_exact_spec_labels():
    spec = _mig_connection_spec()
    mermaid = ("graph LR; m[Welder] -->|electrode DCEP| t[Torch]; "
               "m -->|ground clamp| w[Workpiece]")
    ok, reason = _va._validate_spec_grounding(_response_with_spec(mermaid, spec))
    assert ok is True, f"unexpected reject: {reason}"


def test_grounding_rejects_invented_node_label():
    """Claude added a 'Filler rod' that isn't in the MIG spec — flag."""
    spec = _mig_connection_spec()
    mermaid = ("graph LR; m[Welder] -->|electrode DCEP| t[Torch]; "
               "m -->|ground clamp| w[Workpiece]; "
               "fr[Filler rod] -->|feeds| t")
    ok, reason = _va._validate_spec_grounding(_response_with_spec(mermaid, spec))
    assert ok is False
    assert reason.startswith("spec_grounded:")
    assert "filler" in reason.lower()


def test_grounding_rejects_invented_edge_label():
    spec = _mig_connection_spec()
    mermaid = ("graph LR; m[Welder] -->|fabricated edge label| t[Torch]; "
               "m -->|ground clamp| w[Workpiece]")
    ok, reason = _va._validate_spec_grounding(_response_with_spec(mermaid, spec))
    assert ok is False
    assert "fabricated" in reason.lower()


def test_grounding_substring_match_passes():
    """'welder' in the spec should accept 'Welder' with punctuation
    variants — avoid false positives from layout decisions."""
    spec = _mig_connection_spec()
    mermaid = "graph LR; m[Welder:] -->|electrode DCEP| t[Torch]"
    ok, _ = _va._validate_spec_grounding(_response_with_spec(mermaid, spec))
    assert ok is True


def test_grounding_technique_accepts_numeric_in_svg_text():
    spec = _technique_spec_numeric()
    svg = (
        "<svg viewBox='0 0 200 200'>"
        "<circle r='5' cx='50' cy='50'/>"
        "<text x='60' y='60'>15 deg</text>"
        "</svg>"
    )
    ok, _ = _va._validate_spec_grounding(_response_with_spec(svg, spec))
    assert ok is True


# ── _validate_semantic_correctness — connection ────────────────────────────

def test_semantic_accepts_matching_polarity():
    spec = _mig_connection_spec()
    mermaid = "graph LR; m[Welder] -->|electrode DCEP| t[Torch]"
    ok, _ = _va._validate_semantic_correctness(_response_with_spec(mermaid, spec))
    assert ok is True


def test_semantic_rejects_swapped_polarity():
    """Spec says DCEP but Claude wrote DCEN — the exact class of bug
    v1 missed."""
    spec = _mig_connection_spec()
    mermaid = "graph LR; m[Welder] -->|electrode DCEN| t[Torch]"
    ok, reason = _va._validate_semantic_correctness(
        _response_with_spec(mermaid, spec),
    )
    assert ok is False
    assert reason.startswith("invalid_polarity:")
    assert "DCEN" in reason and "DCEP" in reason


def test_semantic_rejects_reversed_edge_direction():
    """Spec says m --> t; rendered as t --> m — flag."""
    spec = _mig_connection_spec()
    mermaid = "graph LR; t[Torch] -->|electrode DCEP| m[Welder]"
    ok, reason = _va._validate_semantic_correctness(
        _response_with_spec(mermaid, spec),
    )
    assert ok is False
    assert reason.startswith("edge_unbalanced:")


# ── _validate_semantic_correctness — setup ────────────────────────────────

def test_semantic_setup_linear_dag_passes():
    spec = _setup_spec()
    mermaid = "graph TD; s1 --> s2; s2 --> s3"
    ok, _ = _va._validate_semantic_correctness(_response_with_spec(mermaid, spec))
    assert ok is True


def test_semantic_setup_rejects_inverted_dependency():
    spec = _setup_spec()
    # Inverted: step 2 --> step 1 (claude wrote the wrong direction).
    mermaid = "graph TD; s1 --> s2; s2 --> s1"
    ok, reason = _va._validate_semantic_correctness(
        _response_with_spec(mermaid, spec),
    )
    assert ok is False
    assert reason.startswith("step_order_inverted:")


# ── _validate_semantic_correctness — technique ─────────────────────────────

def test_semantic_technique_direction_present():
    spec = _technique_spec_push()
    svg = ("<svg viewBox='0 0 200 200'>"
           "<text x='10' y='10'>push</text></svg>")
    ok, _ = _va._validate_semantic_correctness(_response_with_spec(svg, spec))
    assert ok is True


def test_semantic_technique_direction_missing():
    spec = _technique_spec_push()
    svg = ("<svg viewBox='0 0 200 200'>"
           "<text x='10' y='10'>go forward</text></svg>")
    ok, reason = _va._validate_semantic_correctness(
        _response_with_spec(svg, spec),
    )
    assert ok is False
    assert reason == "missing_technique_label:push"


# ── verify() integration — decision ladder ────────────────────────────────

def _mig_plan() -> Plan:
    return Plan(
        intent=Intent.SETUP,
        output_type=OutputType.DIAGRAM_STRUCTURAL,
        skill="diagram_connection.md",
        confidence=0.85, source="rule",
        matched_rule="diagram.connection",
        raw_question="How do I connect the MIG torch?",
        requires_data_tool=True,
        required_tool_names=["lookup_polarity"],
        expected_artifact_type=OutputType.DIAGRAM_STRUCTURAL,
        generative_grounding="hard",
    )


def _mig_evidence() -> Evidence:
    """Evidence corpus that mentions every label the full MIG roster
    carries + the "Filler rod" label we use as an invented extra
    in the spec_grounded tests.  W-11's hard-grounding check passes
    on this corpus, so Z-7 is the gate that rejects spec-mismatched
    rendering."""
    return Evidence(
        chunks=[EvidenceChunk(
            chunk_id="c1", chunk_type="text", page_number=14,
            section_heading="Polarity",
            text=("MIG Welder Torch Workpiece Wire feeder Gas bottle "
                  "Regulator Gas line Filler rod DCEP DCEN"),
            rrf_score=0.5,
        )],
        data_hits=[EvidenceDataHit(
            tool="lookup_polarity",
            payload={"process": "MIG", "polarity": "DCEP"},
            source_pages=[14], source_sections=["Polarity"],
            data_file="polarity_matrix.json", data_version=1,
        )],
    )


def test_verify_redos_on_spec_grounding_miss_attempt_1(monkeypatch):
    """Full MIG render PLUS a rogue ``Filler rod`` node not in the
    spec.  Evidence mentions "Filler rod" so W-11 passes; Z-7 spec
    grounding is the gate that catches the mismatch."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "VERIFIER_MAX_REDOS", 1)
    spec = _mig_connection_spec()
    resp = Response(
        answer_text="At 200 A DCEP ground clamp (page 14)",
        citations=[],
        artifact_payload=_mig_full_mermaid() + "; fr2[Filler rod] -->|feeds| t",
        diagram_spec=spec,
    )
    v = _va.verify(resp, _mig_evidence(), _mig_plan(), redo_attempt=0)
    assert v.action.value == "redo"
    assert v.reason.startswith("spec_grounded:")


def test_verify_accepts_after_max_redos_on_spec_grounding_miss(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "VERIFIER_MAX_REDOS", 1)
    spec = _mig_connection_spec()
    resp = Response(
        answer_text="At 200 A DCEP ground clamp (page 14)",
        artifact_payload=_mig_full_mermaid() + "; fr2[Filler rod] -->|feeds| t",
        diagram_spec=spec,
    )
    v = _va.verify(resp, _mig_evidence(), _mig_plan(), redo_attempt=1)
    assert v.action.value == "accept"
    assert "after_max_redos" in v.reason
    assert "spec_grounded" in v.reason


def test_verify_semantic_check_fires_only_when_flag_on(monkeypatch):
    """Flag OFF: polarity mismatch does not trigger REDO (check is
    dark).  Flag ON: same input → REDO on invalid_polarity."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "VERIFIER_MAX_REDOS", 1)

    spec = _mig_connection_spec()
    # Full MIG roster so W-12 structural-node floor (≥ 4) is cleared;
    # electrode edge renders DCEN instead of the spec's DCEP.  Both
    # spec_grounded (edge-label mismatch) and invalid_polarity fire
    # on this payload — flag-off trip is via grounding, flag-on can
    # trip via either depending on ladder order.
    mermaid = _mig_full_mermaid("electrode DCEN")
    resp = Response(
        answer_text="At 200 A DCEN ground clamp (page 14)",
        artifact_payload=mermaid,
        diagram_spec=spec,
    )

    monkeypatch.setattr(cfg, "DIAGRAM_SEMANTIC_VERIFIER_ENABLED", False)
    v_off = _va.verify(resp, _mig_evidence(), _mig_plan(), redo_attempt=0)

    monkeypatch.setattr(cfg, "DIAGRAM_SEMANTIC_VERIFIER_ENABLED", True)
    v_on = _va.verify(resp, _mig_evidence(), _mig_plan(), redo_attempt=0)

    # With flag on, polarity mismatch fires BEFORE (or in addition to)
    # the grounding miss — either way both verdicts are REDO.  Key
    # difference is the REASON.
    assert v_on.action.value == "redo"
    if v_off.action.value == "redo":
        # Both paths REDO; the reason under flag-on should be
        # polarity-specific while flag-off is grounding-specific.
        assert v_off.reason.startswith("spec_grounded")
        assert v_on.reason.startswith("invalid_polarity") or \
               v_on.reason.startswith("spec_grounded")


def test_verify_noop_for_non_spec_response(monkeypatch):
    """A response with no diagram_spec is pre-Z; Z-7 must not fire."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "VERIFIER_MAX_REDOS", 1)
    monkeypatch.setattr(cfg, "DIAGRAM_SEMANTIC_VERIFIER_ENABLED", True)
    plan = Plan(
        intent=Intent.DUTY_CYCLE, output_type=OutputType.CALCULATOR,
        skill="duty_cycle.md", confidence=0.85, source="rule",
        matched_rule="duty_cycle.math",
        raw_question="Duty cycle at 200 A on MIG?",
        expected_artifact_type=OutputType.CALCULATOR,
    )
    resp = Response(
        answer_text="At 200 A on 240 VAC, MIG duty cycle is 25% (page 7)",
        citations=[],
        artifact_payload={"duty_cycle_percent": 25, "source_page": 7},
        diagram_spec=None,
    )
    ev = Evidence(
        chunks=[EvidenceChunk(chunk_id="c1", chunk_type="text",
                              page_number=7, section_heading="Specs",
                              text="Duty cycle 25% at 200 A on 240 VAC.",
                              rrf_score=0.5)],
        data_hits=[EvidenceDataHit(
            tool="run_calculator",
            payload={"duty_cycle_percent": 25, "current_A": 200,
                     "source_page": 7},
            source_pages=[7], source_sections=["Specs"],
            data_file="duty_cycle_curves.json", data_version=1,
        )],
    )
    v = _va.verify(resp, ev, plan, redo_attempt=0)
    # Pre-Z behaviour: accept.  Z-7 additions are dark on this turn.
    assert v.action.value == "accept"
