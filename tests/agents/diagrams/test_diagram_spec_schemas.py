"""Phase Z-1 — DiagramSpec schemas.

Pins the typed contract every downstream layer relies on:

  * GroundingRef invariants (at-least-one-anchor semantics),
  * ComponentNode / Socket / Connection shapes,
  * ConnectionSpec / SetupSpec / TechniqueSpec completeness rules,
  * SetupSpec contiguous-step + forward-ref guards,
  * TechniqueSpec "any-of {numerics, direction, motion}" gate,
  * SpecValidationResult ok-vs-failures invariant,
  * Response carries diagram_spec + degraded fields and round-trips
    through to_dict() via model_dump().
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.diagram_spec import (
    Anchor,
    ComponentNode,
    Connection,
    ConnectionSpec,
    DirectionHint,
    ExtractedFieldRecord,
    GroundingRef,
    MotionHint,
    Numeric,
    SetupSpec,
    SetupStep,
    Socket,
    SpecValidationFailure,
    SpecValidationResult,
    TechniqueSpec,
)
from app.schemas.agent import Response


# ── GroundingRef ───────────────────────────────────────────────────────────

def test_grounding_ref_default_all_none_is_not_anchored():
    r = GroundingRef()
    assert r.is_anchored is False


def test_grounding_ref_chunk_id_is_anchored():
    assert GroundingRef(chunk_id="c1").is_anchored is True


def test_grounding_ref_tool_is_anchored():
    assert GroundingRef(tool="lookup_polarity").is_anchored is True


def test_grounding_ref_page_only_is_not_anchored():
    """Page without a chunk/tool is synthetic — not good enough for
    the grounding validator in §Z-2."""
    assert GroundingRef(page=7, section="Specs").is_anchored is False


def test_grounding_ref_is_frozen():
    r = GroundingRef(page=7)
    with pytest.raises(ValidationError):
        r.page = 8


# ── ExtractedFieldRecord ───────────────────────────────────────────────────

def test_extracted_field_record_confidence_bounds():
    with pytest.raises(ValidationError):
        ExtractedFieldRecord(
            key="x", value="v", layer="pattern", confidence=1.1,
        )
    with pytest.raises(ValidationError):
        ExtractedFieldRecord(
            key="x", value="v", layer="pattern", confidence=-0.01,
        )


def test_extracted_field_record_layer_enum():
    with pytest.raises(ValidationError):
        ExtractedFieldRecord(
            key="x", value="v", layer="not-a-layer", confidence=0.5,
        )


# ── ConnectionSpec ─────────────────────────────────────────────────────────

def _ref(chunk_id: str = "c1", page: int = 1) -> GroundingRef:
    return GroundingRef(chunk_id=chunk_id, page=page)


def _connection_spec_ok() -> ConnectionSpec:
    return ConnectionSpec(
        title="MIG connection",
        confidence=0.9,
        components=[
            ComponentNode(id="m", label="Welder", kind="machine",
                          label_conf=0.9, label_ref=_ref("c1")),
            ComponentNode(id="t", label="MIG gun", kind="torch",
                          label_conf=0.9, label_ref=_ref("c1")),
        ],
        sockets=[],
        connections=[
            Connection(from_id="m", to_id="t", label="electrode",
                       polarity="DCEP", polarity_source="lookup_polarity",
                       ref=_ref("c1")),
        ],
    )


def test_connection_spec_accepts_valid_payload():
    spec = _connection_spec_ok()
    assert spec.kind == "connection"
    assert len(spec.connections) == 1


def test_connection_spec_rejects_zero_connections():
    with pytest.raises(ValidationError):
        ConnectionSpec(
            title="bad", confidence=0.9,
            components=[ComponentNode(id="m", label="X", kind="machine",
                                      label_conf=0.9, label_ref=_ref())],
            connections=[],
        )


def test_connection_spec_invalid_polarity_rejected():
    with pytest.raises(ValidationError):
        Connection(from_id="a", to_id="b", label="x",
                   polarity="DC+", ref=_ref())


def test_connection_spec_invalid_component_kind_rejected():
    with pytest.raises(ValidationError):
        ComponentNode(id="x", label="X", kind="ufo",
                      label_conf=0.9, label_ref=_ref())


# ── SetupSpec ──────────────────────────────────────────────────────────────

def _step(n: int, label: str = "Connect cable", deps: list[int] | None = None) -> SetupStep:
    return SetupStep(step_no=n, label=label,
                     depends_on=deps or [], ref=_ref(f"c{n}"))


def _setup_spec_ok() -> SetupSpec:
    return SetupSpec(
        title="Setup",
        confidence=0.85,
        steps=[_step(1), _step(2, deps=[1]), _step(3, deps=[2])],
    )


def test_setup_spec_accepts_linear_dag():
    spec = _setup_spec_ok()
    assert len(spec.steps) == 3


def test_setup_spec_rejects_fewer_than_three_steps():
    with pytest.raises(ValidationError):
        SetupSpec(title="x", confidence=0.9, steps=[_step(1), _step(2)])


def test_setup_spec_rejects_non_contiguous_numbering():
    with pytest.raises(ValidationError) as exc:
        SetupSpec(
            title="x", confidence=0.9,
            steps=[_step(1), _step(3), _step(4)],  # skips 2
        )
    assert "contiguous" in str(exc.value)


def test_setup_spec_rejects_forward_reference():
    """Forward refs are cycles waiting to happen — rejected early."""
    with pytest.raises(ValidationError) as exc:
        SetupSpec(
            title="x", confidence=0.9,
            steps=[_step(1), _step(2, deps=[3]), _step(3)],
        )
    assert "forward reference" in str(exc.value)


def test_setup_step_label_rejected_over_8_words():
    with pytest.raises(ValidationError):
        SetupStep(
            step_no=1, ref=_ref(),
            label="this setup step label has far too many words to render",
        )


def test_setup_step_label_8_words_exactly_ok():
    step = SetupStep(
        step_no=1, ref=_ref(),
        label="this label is exactly eight words long okay",
    )
    assert step.label.split().__len__() == 8


# ── TechniqueSpec ──────────────────────────────────────────────────────────

def test_technique_spec_numeric_only_ok():
    spec = TechniqueSpec(
        title="Angle", confidence=0.9,
        numerics=[Numeric(quantity="angle", value=15.0, unit="deg",
                          ref=_ref())],
    )
    assert spec.direction is None
    assert spec.motion is None


def test_technique_spec_direction_only_ok():
    """'Push vs drag' case — direction cue is enough, no numeric
    required.  v1 would have rejected this."""
    spec = TechniqueSpec(
        title="Push vs drag", confidence=0.8,
        direction=DirectionHint(kind="push", ref=_ref()),
    )
    assert spec.numerics == []
    assert spec.motion is None


def test_technique_spec_motion_only_ok():
    spec = TechniqueSpec(
        title="Weave or stringer", confidence=0.8,
        motion=MotionHint(kind="stringer", ref=_ref()),
    )
    assert spec.numerics == []


def test_technique_spec_requires_at_least_one_signal():
    with pytest.raises(ValidationError) as exc:
        TechniqueSpec(title="Empty", confidence=0.9)
    assert "numerics, direction, motion" in str(exc.value)


def test_technique_spec_anchors_optional():
    spec = TechniqueSpec(
        title="Angle", confidence=0.9,
        numerics=[Numeric(quantity="angle", value=15, unit="deg",
                          ref=_ref())],
        anchors=[Anchor(role="torch", x=60, y=40),
                 Anchor(role="workpiece", x=60, y=140)],
    )
    assert len(spec.anchors) == 2


# ── SpecValidationResult ───────────────────────────────────────────────────

def test_validation_result_ok_with_no_failures():
    r = SpecValidationResult(ok=True)
    assert r.failures == []


def test_validation_result_ok_rejects_nonempty_failures():
    with pytest.raises((ValidationError, ValueError)):
        SpecValidationResult(
            ok=True,
            failures=[SpecValidationFailure(code="x", detail="y")],
        )


def test_validation_result_not_ok_requires_failures():
    with pytest.raises((ValidationError, ValueError)):
        SpecValidationResult(ok=False, failures=[])


def test_validation_result_failure_shape():
    r = SpecValidationResult(
        ok=False,
        failures=[
            SpecValidationFailure(
                code="consistency:polarity_mismatch",
                field="connections[0].polarity",
                detail="spec says DCEP but polarity_matrix.json says DCEN",
            ),
        ],
    )
    assert r.failures[0].code == "consistency:polarity_mismatch"
    assert r.failures[0].field.startswith("connections")


# ── Response gains diagram_spec + degraded ─────────────────────────────────

def test_response_defaults_have_no_spec_and_not_degraded():
    """Non-diagram turns: new fields default to None / False, no
    change to the pre-Z response shape from a caller's POV."""
    r = Response(answer_text="hello")
    assert r.diagram_spec is None
    assert r.degraded is False
    d = r.to_dict()
    assert d["diagram_spec"] is None
    assert d["degraded"] is False


def test_response_carries_spec_and_degraded_flag():
    spec = _connection_spec_ok()
    r = Response(
        answer_text="graph LR; m-->t",
        diagram_spec=spec,
        degraded=True,
    )
    d = r.to_dict()
    # Spec round-trips through model_dump — dict payload, not the object.
    assert isinstance(d["diagram_spec"], dict)
    assert d["diagram_spec"]["kind"] == "connection"
    assert d["diagram_spec"]["confidence"] == 0.9
    assert d["degraded"] is True


def test_response_spec_may_be_any_model_like_object():
    """The Response dataclass is typed Any | None to avoid a hard
    import from schemas/diagram_spec into the agent schema module;
    any object exposing ``model_dump`` is acceptable."""
    class _Shim:
        def model_dump(self):
            return {"kind": "connection", "fake": True}
    r = Response(answer_text="x", diagram_spec=_Shim())
    assert r.to_dict()["diagram_spec"] == {"kind": "connection", "fake": True}
