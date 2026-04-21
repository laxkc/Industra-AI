"""Phase Z-2 — validate_spec() hard gate.

Pins the contract that Claude's render step depends on:

  * every reason code listed in the plan is reachable from a
    minimal failing input;
  * ok=True ONLY when zero failures;
  * the validator never raises — malformed input is reported, not
    thrown;
  * page-presence grounding sub-check is optional (retrieved_pages
    kwarg) and off by default in unit tests.
"""

from __future__ import annotations

import pytest

from app.agents.output_agent import validate_spec
from app.schemas.diagram_spec import (
    Anchor,
    ComponentNode,
    Connection,
    ConnectionSpec,
    DirectionHint,
    GroundingRef,
    MotionHint,
    Numeric,
    SetupSpec,
    SetupStep,
    Socket,
    TechniqueSpec,
)


# ── Helpers ────────────────────────────────────────────────────────────────

def _anchored(page: int = 1, chunk_id: str | None = "c1",
              tool: str | None = None,
              section: str | None = None) -> GroundingRef:
    return GroundingRef(page=page, chunk_id=chunk_id, tool=tool, section=section)


def _synthetic(page: int = 1) -> GroundingRef:
    """Unanchored ref — page only, no chunk/tool.  The grounding
    layer rejects these."""
    return GroundingRef(page=page)


def _connection_ok() -> ConnectionSpec:
    return ConnectionSpec(
        title="MIG connection",
        confidence=0.9,
        components=[
            ComponentNode(id="m", label="Welder", kind="machine",
                          label_conf=0.9, label_ref=_anchored()),
            ComponentNode(id="t", label="MIG gun", kind="torch",
                          label_conf=0.9, label_ref=_anchored()),
        ],
        sockets=[
            Socket(component_id="m", role="electrode_socket",
                   label="Electrode", ref=_anchored()),
        ],
        connections=[
            Connection(from_id="m", to_id="t", label="electrode",
                       polarity="DCEP", polarity_source="lookup_polarity",
                       ref=_anchored()),
        ],
    )


def _setup_ok() -> SetupSpec:
    return SetupSpec(
        title="Setup", confidence=0.85,
        steps=[
            SetupStep(step_no=1, label="Plug in welder",  ref=_anchored()),
            SetupStep(step_no=2, label="Attach ground",   ref=_anchored(), depends_on=[1]),
            SetupStep(step_no=3, label="Select polarity", ref=_anchored(), depends_on=[2]),
        ],
    )


def _technique_ok() -> TechniqueSpec:
    return TechniqueSpec(
        title="15 degree torch angle",
        confidence=0.85,
        numerics=[Numeric(quantity="angle", value=15.0, unit="deg",
                          ref=_anchored())],
        anchors=[Anchor(role="torch", x=60, y=40),
                 Anchor(role="workpiece", x=60, y=140)],
    )


# ── Happy paths ────────────────────────────────────────────────────────────

def test_valid_connection_spec_validates_ok():
    r = validate_spec(_connection_ok())
    assert r.ok is True
    assert r.failures == []


def test_valid_setup_spec_validates_ok():
    r = validate_spec(_setup_ok())
    assert r.ok is True


def test_valid_technique_spec_validates_ok():
    r = validate_spec(_technique_ok())
    assert r.ok is True


# ── Connection — completeness ──────────────────────────────────────────────

def test_connection_dangling_from_id_is_reported():
    spec = _connection_ok()
    spec = spec.model_copy(update={
        "connections": [Connection(
            from_id="ghost", to_id="t", label="x",
            ref=_anchored(),
        )],
    })
    r = validate_spec(spec)
    assert r.ok is False
    codes = [f.code for f in r.failures]
    assert "completeness:dangling_reference" in codes


def test_connection_dangling_to_id_is_reported():
    spec = _connection_ok()
    spec = spec.model_copy(update={
        "connections": [Connection(
            from_id="m", to_id="ghost", label="x",
            ref=_anchored(),
        )],
    })
    r = validate_spec(spec)
    assert any(f.code == "completeness:dangling_reference"
               and "to_id" in (f.field or "") for f in r.failures)


def test_connection_empty_label_is_reported():
    spec = _connection_ok()
    spec = spec.model_copy(update={
        "connections": [Connection(
            from_id="m", to_id="t", label="   ",
            ref=_anchored(),
        )],
    })
    r = validate_spec(spec)
    assert any(f.code == "completeness:missing_endpoint" for f in r.failures)


def test_connection_socket_dangling_component_is_reported():
    spec = _connection_ok()
    spec = spec.model_copy(update={
        "sockets": [Socket(component_id="ghost", role="electrode_socket",
                           label="X", ref=_anchored())],
    })
    r = validate_spec(spec)
    assert any(f.code == "completeness:dangling_reference"
               and "sockets" in (f.field or "") for f in r.failures)


# ── Connection — consistency ───────────────────────────────────────────────

def test_connection_self_loop_is_reported():
    spec = _connection_ok()
    spec = spec.model_copy(update={
        "connections": [Connection(
            from_id="m", to_id="m", label="loop",
            ref=_anchored(),
        )],
    })
    r = validate_spec(spec)
    assert any(f.code == "consistency:self_loop" for f in r.failures)


def test_connection_polarity_without_source_is_reported():
    spec = _connection_ok()
    spec = spec.model_copy(update={
        "connections": [Connection(
            from_id="m", to_id="t", label="x",
            polarity="DCEP", polarity_source=None,
            ref=_anchored(),
        )],
    })
    r = validate_spec(spec)
    assert any(f.code == "consistency:polarity_mismatch" for f in r.failures)


def test_connection_without_polarity_needs_no_source():
    """polarity_source is only required when polarity is declared."""
    spec = _connection_ok()
    spec = spec.model_copy(update={
        "connections": [Connection(
            from_id="m", to_id="t", label="gas",
            polarity=None, polarity_source=None,
            ref=_anchored(),
        )],
    })
    r = validate_spec(spec)
    assert r.ok is True


# ── Technique — consistency (range checks) ─────────────────────────────────

def test_technique_angle_out_of_range_is_reported():
    spec = TechniqueSpec(
        title="Bogus angle", confidence=0.9,
        numerics=[Numeric(quantity="angle", value=180, unit="deg",
                          ref=_anchored())],
    )
    r = validate_spec(spec)
    assert any(f.code == "consistency:out_of_range" for f in r.failures)


def test_technique_travel_speed_out_of_range_is_reported():
    spec = TechniqueSpec(
        title="Bogus speed", confidence=0.9,
        numerics=[Numeric(quantity="travel_speed", value=500, unit="ipm",
                          ref=_anchored())],
    )
    r = validate_spec(spec)
    assert any(f.code == "consistency:out_of_range" for f in r.failures)


def test_technique_in_range_passes():
    spec = TechniqueSpec(
        title="OK angle", confidence=0.9,
        numerics=[Numeric(quantity="angle", value=45, unit="deg",
                          ref=_anchored())],
    )
    r = validate_spec(spec)
    assert r.ok is True


# ── Grounding layer ────────────────────────────────────────────────────────

def test_synthetic_ref_on_component_is_reported():
    """A ref with page only (no chunk_id/tool) is unanchored — the
    grounding invariant rejects it even when every other layer is
    happy."""
    spec = _connection_ok()
    spec = spec.model_copy(update={
        "components": [
            ComponentNode(id="m", label="Welder", kind="machine",
                          label_conf=0.9, label_ref=_synthetic(7)),
            ComponentNode(id="t", label="MIG gun", kind="torch",
                          label_conf=0.9, label_ref=_anchored()),
        ],
    })
    r = validate_spec(spec)
    assert any(f.code == "grounding:missing_ref" for f in r.failures)


def test_page_not_in_retrieved_pages_is_reported():
    spec = _connection_ok()
    # Default refs use page=1; retrieval scope restricted to {99}.
    r = validate_spec(spec, retrieved_pages={99})
    assert any(f.code == "grounding:page_not_retrieved" for f in r.failures)


def test_page_in_retrieved_pages_passes():
    spec = _connection_ok()
    r = validate_spec(spec, retrieved_pages={1})
    assert r.ok is True


def test_tool_anchored_ref_bypasses_page_check():
    """Refs sourced from a data-layer tool (e.g. lookup_polarity)
    don't need a page — the tool call IS the anchor."""
    spec = _connection_ok()
    spec = spec.model_copy(update={
        "connections": [Connection(
            from_id="m", to_id="t", label="electrode",
            polarity="DCEP", polarity_source="lookup_polarity",
            ref=GroundingRef(tool="lookup_polarity"),  # no page
        )],
    })
    r = validate_spec(spec, retrieved_pages={1})
    assert r.ok is True


# ── All-layer interaction ──────────────────────────────────────────────────

def test_multiple_failures_all_reported():
    """Validator does not short-circuit — ops read one report and
    see every problem in the spec."""
    spec = _connection_ok()
    bad = Connection(
        from_id="ghost", to_id="ghost",          # dangling + self-loop
        label="", polarity="DCEP", polarity_source=None,   # empty label + no source
        ref=_synthetic(999),                      # unanchored + page not retrieved
    )
    spec = spec.model_copy(update={"connections": [bad]})
    r = validate_spec(spec, retrieved_pages={1})
    codes = {f.code for f in r.failures}
    assert "completeness:dangling_reference" in codes
    assert "completeness:missing_endpoint" in codes
    assert "consistency:self_loop" in codes
    assert "consistency:polarity_mismatch" in codes
    assert "grounding:missing_ref" in codes


def test_ok_result_has_no_failures():
    r = validate_spec(_connection_ok(), retrieved_pages={1})
    assert r.ok is True
    assert r.failures == []


def test_validator_never_raises_on_unknown_kind(monkeypatch):
    """A future spec kind must report a completeness failure, not
    crash the responder."""
    class _Fake:
        pass
    r = validate_spec(_Fake())
    assert r.ok is False
    assert any(f.code == "completeness:unknown_kind" for f in r.failures)
