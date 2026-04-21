"""Phase Z-1 — DiagramSpec (v2) schemas.

The deterministic "what Claude renders" payload for task-specific
diagram skills (connection / setup / technique).  Built by
``output_agent.build_<kind>_spec`` from :class:`Evidence`, gated by
:func:`output_agent.validate_spec`, then injected into the
responder's prompt so Claude's freedom is reduced to layout +
styling — nodes, edges, labels, numerics, polarities all come from
the spec, not the LLM.

Invariants pinned by this file (verified by tests):

  * Every node / connection / numeric carries a
    :class:`GroundingRef`.  A spec with any unanchored field is
    rejected by the grounding validator (§Z-2).
  * ``confidence`` ∈ [0, 1] and is the weakest-link min over the
    kind's required fields (computed upstream by the extractor
    stack's combiner).
  * ``extraction_trail`` is the audit log of every layer's
    contribution — ops can reconstruct *why* this spec came out.
  * Three kinds exist and they are NOT interchangeable:
    - ``connection`` → targets ``DIAGRAM_STRUCTURAL`` (Mermaid)
    - ``setup``      → targets ``DIAGRAM_STRUCTURAL`` (Mermaid)
    - ``technique``  → targets ``DIAGRAM_SPATIAL``   (SVG)
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


# ── Shared primitives ──────────────────────────────────────────────────────

class GroundingRef(BaseModel):
    """Where a value came from in the retrieved evidence.

    At least one of (``chunk_id``, ``tool``) must be non-null for
    the grounding validator to accept the field.  ``page`` + ``section``
    are ops-friendly context for a human reading the trace.
    """
    page:     int | None = None
    section:  str | None = None
    chunk_id: str | None = None
    tool:     str | None = None

    model_config = {"frozen": True}

    @property
    def is_anchored(self) -> bool:
        """True iff the ref points at a concrete retrieved artefact.
        Synthetic refs (page-only, no chunk) don't count."""
        return (self.chunk_id is not None) or (self.tool is not None)


class ExtractedFieldRecord(BaseModel):
    """Pydantic mirror of :class:`app.agents._extractors.ExtractedField`.

    Used purely for audit-log serialisation on ``DiagramSpec.extraction_trail``.
    The extractor stack works with the lighter dataclass version;
    the spec carries the JSON-friendly view.
    """
    key:           str
    value:         Any
    layer:         Literal["pattern", "keyword", "anchor"]
    confidence:    float = Field(ge=0.0, le=1.0)
    grounding_ref: GroundingRef | None = None


# ── Connection spec ────────────────────────────────────────────────────────

ComponentKind = Literal[
    "machine", "torch", "workpiece", "ground_clamp", "electrode",
    "filler_rod", "gas_line", "gas_bottle", "regulator", "cable",
    "wire_feeder",
]

Polarity = Literal["DCEP", "DCEN", "AC"]


class ComponentNode(BaseModel):
    """A physical part in a connection diagram."""
    id:            str
    label:         str
    kind:          ComponentKind
    label_conf:    float = Field(ge=0.0, le=1.0)
    label_ref:     GroundingRef


class Socket(BaseModel):
    """A socket on a machine tying a component to a role
    (electrode vs. ground)."""
    component_id: str
    role:         Literal["electrode_socket", "ground_socket"]
    label:        str
    ref:          GroundingRef


class Connection(BaseModel):
    """One edge in a connection diagram.

    ``polarity_source`` names the data-layer tool that produced the
    polarity value (e.g. ``"lookup_polarity"``) — the semantic
    verifier uses this to cross-check the rendered polarity against
    ``polarity_matrix.json``.
    """
    from_id:         str
    to_id:           str
    label:           str
    polarity:        Polarity | None = None
    polarity_source: str | None = None
    cable_type:      str | None = None
    ref:             GroundingRef


# ── Setup spec ─────────────────────────────────────────────────────────────

DependencyKind = Literal["linear", "conditional", "parallel"]


class SetupStep(BaseModel):
    """One step in an ordered setup diagram.

    ``depends_on`` only references lower-numbered steps — the
    consistency validator rejects forward refs and cycles.
    ``label`` is capped at 8 words to match the W-12 flowchart
    validator's label-length rule.
    """
    step_no:         int = Field(ge=1)
    label:           str
    depends_on:      list[int] = Field(default_factory=list)
    dependency_kind: DependencyKind = "linear"
    ref:             GroundingRef

    @field_validator("label")
    @classmethod
    def _label_word_cap(cls, v: str) -> str:
        if len(v.split()) > 8:
            raise ValueError("setup step label exceeds 8-word cap")
        return v


# ── Technique spec ─────────────────────────────────────────────────────────

TechniqueDirection = Literal["push", "drag", "uphill", "downhill"]
TechniqueMotion    = Literal["weave", "stringer", "oscillate"]
NumericQuantity    = Literal["angle", "travel_speed", "stickout", "arc_length"]


class Anchor(BaseModel):
    """Positional hint for an element in a technique SVG.

    ``(x, y)`` is a *hint*, not a hard coord — Claude finalises
    placement within the viewBox during rendering.
    """
    role:  Literal["torch", "workpiece", "filler"]
    x:     float
    y:     float


class Numeric(BaseModel):
    """A grounded numeric (angle, travel speed, etc.) that MUST
    appear verbatim in the rendered SVG's text."""
    quantity: NumericQuantity
    value:    float
    unit:     str
    ref:      GroundingRef


class DirectionHint(BaseModel):
    kind: TechniqueDirection
    ref:  GroundingRef


class MotionHint(BaseModel):
    kind: TechniqueMotion
    ref:  GroundingRef


# ── Spec base + three kinds ────────────────────────────────────────────────

SpecKind = Literal["connection", "setup", "technique"]


class DiagramSpec(BaseModel):
    """Base schema — common fields for every diagram kind."""
    kind:             SpecKind
    title:            str
    spec_version:     int = 1
    confidence:       float = Field(ge=0.0, le=1.0)
    extraction_trail: list[ExtractedFieldRecord] = Field(default_factory=list)
    grounding_refs:   list[GroundingRef] = Field(default_factory=list)

    # Kind-specific payloads — filled only on the matching subclass;
    # keep here so the responder / verifier can access them via the
    # base without isinstance ladders.
    # Each subclass redeclares the relevant field.

    model_config = {"validate_assignment": True}


class ConnectionSpec(DiagramSpec):
    kind:        Literal["connection"] = "connection"
    components:  list[ComponentNode]
    sockets:     list[Socket] = Field(default_factory=list)
    connections: list[Connection]

    @field_validator("connections")
    @classmethod
    def _at_least_one_connection(cls, v: list[Connection]) -> list[Connection]:
        if len(v) < 1:
            raise ValueError("ConnectionSpec requires at least one connection")
        return v


class SetupSpec(DiagramSpec):
    kind:  Literal["setup"] = "setup"
    steps: list[SetupStep]

    @field_validator("steps")
    @classmethod
    def _min_three_steps_and_contiguous(cls, v: list[SetupStep]) -> list[SetupStep]:
        if len(v) < 3:
            raise ValueError("SetupSpec requires at least 3 steps")
        numbers = [s.step_no for s in v]
        if numbers != list(range(1, len(v) + 1)):
            raise ValueError(
                f"SetupSpec step numbers must be contiguous 1..N, got {numbers}"
            )
        # Forward-ref / cycle guard: depends_on only points at lower ids.
        for s in v:
            for dep in s.depends_on:
                if dep >= s.step_no:
                    raise ValueError(
                        f"step {s.step_no} depends_on {dep} — forward reference or cycle"
                    )
        return v


class TechniqueSpec(DiagramSpec):
    """Passes completeness when at least one of
    ``numerics``, ``direction``, ``motion`` is populated.  The
    "push vs drag" class of queries is direction-only; "weave vs
    stringer" is motion-only; both are valid specs.
    """
    kind:      Literal["technique"] = "technique"
    anchors:   list[Anchor] = Field(default_factory=list)
    numerics:  list[Numeric] = Field(default_factory=list)
    direction: DirectionHint | None = None
    motion:    MotionHint | None = None

    @model_validator(mode="after")
    def _at_least_one_signal(self):
        """Completeness gate — fires even when every field is default.
        field_validator won't run on fields that weren't supplied, so
        the any-of rule has to be whole-model."""
        if not self.numerics and self.direction is None and self.motion is None:
            raise ValueError(
                "TechniqueSpec requires at least one of numerics, direction, motion"
            )
        return self


# ── Validation result (§Z-2) ───────────────────────────────────────────────

class SpecValidationFailure(BaseModel):
    """One reason the spec failed validation.  ``code`` is the
    stable, grep-friendly identifier (e.g. ``completeness:no_technique_signal``);
    ``field`` names the failing field when applicable; ``detail`` is a
    human-readable explanation for ops."""
    code:   str
    field:  str | None = None
    detail: str


class SpecValidationResult(BaseModel):
    """Return value of :func:`output_agent.validate_spec`.

    ``ok=True`` iff ``failures`` is empty.  ``validate_spec`` never
    raises — the responder reads ``ok`` and chooses between render,
    degraded render, and fallback.
    """
    ok:       bool
    failures: list[SpecValidationFailure] = Field(default_factory=list)

    @field_validator("ok")
    @classmethod
    def _ok_implies_no_failures(cls, v: bool, info) -> bool:
        # We can't check failures here because Pydantic v2 validates
        # fields in declaration order and 'failures' comes after 'ok'.
        # Instead, expose a model_validator-style helper.
        return v

    def model_post_init(self, __context) -> None:
        if self.ok and self.failures:
            raise ValueError(
                "SpecValidationResult: ok=True but failures is non-empty"
            )
        if not self.ok and not self.failures:
            raise ValueError(
                "SpecValidationResult: ok=False but failures is empty"
            )


# ── Union alias — convenience ──────────────────────────────────────────────

AnyDiagramSpec = ConnectionSpec | SetupSpec | TechniqueSpec


__all__ = [
    "AnyDiagramSpec",
    "Anchor",
    "ComponentKind",
    "ComponentNode",
    "Connection",
    "ConnectionSpec",
    "DependencyKind",
    "DiagramSpec",
    "DirectionHint",
    "ExtractedFieldRecord",
    "GroundingRef",
    "MotionHint",
    "Numeric",
    "NumericQuantity",
    "Polarity",
    "SetupSpec",
    "SetupStep",
    "Socket",
    "SpecKind",
    "SpecValidationFailure",
    "SpecValidationResult",
    "TechniqueDirection",
    "TechniqueMotion",
    "TechniqueSpec",
]
