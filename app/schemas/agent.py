"""
Phase 3 agent-layer contracts.

Defines the five schemas passed between agents:

  * :class:`Plan`         — Planner output (intent + output_type + tool_calls + skill)
  * :class:`ToolCall`     — one scheduled tool invocation inside a Plan
  * :class:`Evidence`     — Retrieval Agent output (chunks + images + tables + data_hits)
  * :class:`Response`     — Responder output (answer_text + citations + artifact_payload)
  * :class:`Citation`     — one page+section reference inside a Response
  * :class:`FinalEvent`   — the SSE event envelope the Orchestrator streams to the browser

These are plain dataclasses with to_dict() so the same structure can be:
  - pickled / serialised for persistence in session_queries.plan_json etc.
  - rendered as JSON for SSE events
  - imported by tests without any external dependency

No anthropic / psycopg / model imports here — keeping the schema module
dependency-free is a deliberate choice so unit tests for any agent can
round-trip the contracts without a live stack.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


# ── Enums ───────────────────────────────────────────────────────────────────

class Intent(str, Enum):
    """Coarse-grained query intent.  Drives skill binding in the Responder."""
    TROUBLESHOOTING = "troubleshooting"
    SETUP           = "setup"
    SPECS           = "specs"
    DUTY_CYCLE      = "duty_cycle"
    SAFETY          = "safety"
    IMAGE_EXPLAIN   = "image_explain"
    GENERAL         = "general"


class OutputType(str, Enum):
    """Final artifact family.

    Phase W-7 (v3 taxonomy split) — ``DIAGRAM`` is a single umbrella
    member that conflates two distinct problems: **topological** graphs
    (components + relationships, best expressed as Mermaid `graph`
    layouts) vs. **spatial** schematics (geometric layout, best
    expressed as inline SVG with coordinates).  The split:

      * ``DIAGRAM_STRUCTURAL`` — Mermaid `graph LR|TD` / `classDiagram`
        / `erDiagram`.  Topology only, no geometry.  Hard-grounded
        (every component label must appear in retrieval evidence — v3
        Phase 4).
      * ``DIAGRAM_SPATIAL`` — inline SVG with explicit `viewBox`,
        primitives, and text labels.  Geometry + labels.  Soft-with-
        constraints grounded (labels must be grounded; numeric values
        verbatim when evidence provides them).

    ``DIAGRAM`` is retained for one deprecation phase so older
    persisted rows round-trip; the planner stops emitting it in W-8,
    the responder + frontend route it as a synonym for
    ``DIAGRAM_STRUCTURAL`` until rows age out.
    """
    TEXT               = "text"
    FLOWCHART          = "flowchart"
    DIAGRAM            = "diagram"             # deprecated post-W-8; keep for rehydration
    DIAGRAM_STRUCTURAL = "diagram_structural"  # W-7
    DIAGRAM_SPATIAL    = "diagram_spatial"     # W-7
    CALCULATOR         = "calculator"
    CONFIGURATOR       = "configurator"
    CARD               = "card"
    TABLE              = "table"
    CLARIFICATION      = "clarification"


class EventType(str, Enum):
    """SSE event type emitted by the Orchestrator."""
    PLAN          = "plan"
    TOOL_START    = "tool_start"
    TOOL_END      = "tool_end"
    EVIDENCE      = "evidence"
    TOKEN         = "token"
    ARTIFACT      = "artifact"
    CLARIFICATION = "clarification"
    VERDICT       = "verdict"
    REDO          = "redo"
    BLOCK         = "block"
    # Phase W-13 — downgrade ladder.  Emitted when a diagram-quality
    # failure after max redos triggers a retry with a different
    # ``expected_artifact_type`` (rung 3: adjacent subtype, or
    # rung 4: text-with-bullets).
    DOWNGRADE     = "downgrade"
    DONE          = "done"
    ERROR         = "error"


class VerdictAction(str, Enum):
    """
    Verifier decision (§7.3 of the refactor plan).

    * ACCEPT   — response is grounded and safety-ok; serve as-is.
    * REDO     — ungrounded spans detected; Orchestrator re-runs the
                 Responder once with a hint describing the ungrounded spans.
    * CLARIFY  — evidence is insufficient or the question is ambiguous
                 after retrieval; emit a ClarificationCard.
    * BLOCK    — safety check failed; suppress the draft answer and serve
                 a safety-only response built from the Verifier's evidence.
    """
    ACCEPT  = "accept"
    REDO    = "redo"
    CLARIFY = "clarify"
    BLOCK   = "block"


# ── Plan ────────────────────────────────────────────────────────────────────

@dataclass
class ToolCall:
    """One scheduled tool invocation.  ``args`` is tool-specific."""
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    parallel: bool = False   # Orchestrator may dispatch parallel=True tools concurrently


@dataclass
class Plan:
    """Planner output (Prompt A)."""
    intent: Intent
    output_type: OutputType
    skill: str                                   # filename under app/skills/ (e.g. "troubleshooting.md")
    confidence: float                            # 0..1
    tool_calls: list[ToolCall] = field(default_factory=list)
    query_expansions: list[str] = field(default_factory=list)
    needs_clarification: bool = False
    clarification_question: str | None = None
    source: str = "rule"                         # "rule" | "llm" | "fallback"
    raw_question: str = ""
    # Phase V — execution-contract flags the Verifier enforces.
    #   requires_data_tool — the turn MUST produce at least one
    #     ``Evidence.data_hits[]`` entry from ``required_tool_names``
    #     (retrieval-only tools don't count; retrieval always fires
    #     and doesn't emit data_hits).
    #   required_tool_names — the specific tool names whose data_hit
    #     must appear in evidence.  Non-empty iff ``requires_data_tool``.
    #   requires_reasoning — the orchestrator must run the reasoning
    #     skill between retrieval and the responder call.
    #   expected_artifact_type — the verifier rejects the turn when the
    #     responder's ``artifact_payload`` doesn't match this shape.
    #     ``None`` for text-only turns where an artifact is optional.
    requires_data_tool: bool = False
    required_tool_names: list[str] = field(default_factory=list)
    requires_reasoning: bool = False
    expected_artifact_type: OutputType | None = None
    # Phase W — the rule name the planner matched (e.g. "duty_cycle.math",
    # "specs.comparison").  Surfaced in turn.trace so a trace line alone
    # can tell which rule fired, not just which intent landed — the
    # fastest way to diagnose planner rule-miss clusters.
    matched_rule: str | None = None
    # Phase W-11 — three-tier generative-artifact grounding; enforced
    # by ``verifier_agent._generative_grounding_check``.  Values:
    # "hard" | "soft" | "soft_with_constraints" | "n/a" (default).
    generative_grounding: str = "n/a"
    # Phase W-13 — the actual artifact type the response shipped with
    # after the downgrade ladder.  Equal to ``expected_artifact_type``
    # on the happy path; diverges only when the orchestrator had to
    # fall back to an adjacent subtype or plain text because the
    # verifier exhausted max redos on quality failures.
    # The frontend reads ``effective != expected`` as the trigger for
    # the "showing X instead of Y" note.
    effective_artifact_type: OutputType | None = None

    @property
    def is_generative_artifact(self) -> bool:
        """Phase W-5 (v2 I-1): the turn generates a diagram / flowchart
        from LLM reasoning rather than retrieval grounding.  Thin
        evidence is acceptable for these — the reasoner + responder
        can emit Mermaid / SVG from structural understanding alone.

        Phase W-7 extended the set with the two diagram subtypes:
        structural (Mermaid graph) and spatial (inline SVG).  The
        legacy ``DIAGRAM`` umbrella is retained during the
        deprecation window so older plans still bypass correctly.
        """
        return self.expected_artifact_type in {
            OutputType.FLOWCHART,
            OutputType.DIAGRAM,
            OutputType.DIAGRAM_STRUCTURAL,
            OutputType.DIAGRAM_SPATIAL,
        }

    def to_dict(self) -> dict:
        return {
            "intent":                 self.intent.value,
            "output_type":            self.output_type.value,
            "skill":                  self.skill,
            "confidence":             float(self.confidence),
            "tool_calls":             [asdict(t) for t in self.tool_calls],
            "query_expansions":       list(self.query_expansions),
            "needs_clarification":    bool(self.needs_clarification),
            "clarification_question": self.clarification_question,
            "source":                 self.source,
            "raw_question":           self.raw_question,
            "requires_data_tool":     bool(self.requires_data_tool),
            "required_tool_names":    list(self.required_tool_names),
            "requires_reasoning":     bool(self.requires_reasoning),
            "expected_artifact_type": (
                self.expected_artifact_type.value
                if self.expected_artifact_type is not None else None
            ),
            "matched_rule":           self.matched_rule,
            "generative_grounding":   self.generative_grounding,
        }


# ── Evidence ────────────────────────────────────────────────────────────────

@dataclass
class EvidenceChunk:
    """One retrieved chunk — slim subset of RetrievalResult for the agent layer."""
    chunk_id: str
    chunk_type: str
    page_number: int
    section_heading: str
    text: str
    rrf_score: float
    image_path: str | None = None
    source_tool: str = "retrieve_chunks"


@dataclass
class EvidenceDataHit:
    """One deterministic data-layer HIT captured inside Evidence."""
    tool: str                                   # e.g. "run_calculator"
    payload: dict[str, Any]
    source_pages: list[int] = field(default_factory=list)
    source_sections: list[str] = field(default_factory=list)
    data_file: str = ""
    data_version: int = 0


@dataclass
class Evidence:
    """Retrieval Agent output."""
    chunks: list[EvidenceChunk] = field(default_factory=list)
    data_hits: list[EvidenceDataHit] = field(default_factory=list)
    was_truncated: bool = False
    budget_remaining: int = 0
    tool_errors: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "chunks":           [asdict(c) for c in self.chunks],
            "data_hits":        [asdict(h) for h in self.data_hits],
            "was_truncated":    bool(self.was_truncated),
            "budget_remaining": int(self.budget_remaining),
            "tool_errors":      list(self.tool_errors),
        }

    def is_thin(self, min_chunks: int = 3, min_rrf: float = 0.05) -> bool:
        """Helper for the Orchestrator's fallback decision matrix (§8.1)."""
        strong = [c for c in self.chunks if c.rrf_score >= min_rrf]
        return len(strong) < min_chunks and not self.data_hits


# ── Response ────────────────────────────────────────────────────────────────

@dataclass
class Citation:
    """One page + section reference inside a Response.

    ``document_id`` is the manual the page belongs to.  Populated by the
    orchestrator at emit time (Phase 5 of docs/web-refactor-plan.md) so the
    frontend PageViewer can resolve ``/api/assets/documents/{document_id}/
    images/page_{page}_screenshot.png`` without needing a separate lookup.
    Kept optional for backward compatibility with historical rows.
    """
    page: int
    section: str
    chunk_id: str | None = None
    source_tool: str = "retrieve_chunks"
    document_id: str | None = None


@dataclass
class Response:
    """Responder output (Prompt B)."""
    answer_text: str
    citations: list[Citation] = field(default_factory=list)
    artifact_payload: dict[str, Any] | None = None   # shape depends on OutputType
    safety_notes: list[str] = field(default_factory=list)
    confidence_band: str = "medium"                  # "high" | "medium" | "low"
    unresolved: list[str] = field(default_factory=list)
    skill_used: str = ""
    # Phase Z-1 — when a task-specific diagram skill built a
    # validated spec, it rides on the Response for the verifier +
    # trace to consume.  None for every non-diagram turn, which is
    # the vast majority of traffic.
    diagram_spec: Any | None = None
    # Phase Z-1 — True when the spec's confidence landed in the
    # [0.4, 0.7) degraded band; the frontend surfaces this as a
    # "Low-confidence diagram" badge.
    degraded: bool = False

    def to_dict(self) -> dict:
        spec_payload = None
        if self.diagram_spec is not None:
            dump = getattr(self.diagram_spec, "model_dump", None)
            spec_payload = dump() if dump is not None else self.diagram_spec
        return {
            "answer_text":      self.answer_text,
            "citations":        [asdict(c) for c in self.citations],
            "artifact_payload": self.artifact_payload,
            "safety_notes":     list(self.safety_notes),
            "confidence_band":  self.confidence_band,
            "unresolved":       list(self.unresolved),
            "skill_used":       self.skill_used,
            "diagram_spec":     spec_payload,
            "degraded":         bool(self.degraded),
        }


# ── Verification ────────────────────────────────────────────────────────────

@dataclass
class Verification:
    """Verifier output (Prompt C).  Phase V adds two structural
    invariants — ``shape_ok`` (artifact matches plan.output_type) and
    ``tool_ok`` (plan.requires_data_tool was satisfied) — alongside
    the existing grounding / safety signals.  Both default to True so
    turns with no contract flags behave exactly as before."""
    action: VerdictAction
    grounded: bool
    safety_ok: bool
    ungrounded_spans: list[str] = field(default_factory=list)
    missing_safety_notes: list[str] = field(default_factory=list)
    reason: str = ""
    source: str = "rule"            # "rule" | "llm" | "fallback" | "timeout"
    latency_ms: int = 0
    shape_ok: bool = True
    tool_ok: bool = True

    def to_dict(self) -> dict:
        return {
            "action":                self.action.value,
            "grounded":              bool(self.grounded),
            "safety_ok":             bool(self.safety_ok),
            "ungrounded_spans":      list(self.ungrounded_spans),
            "missing_safety_notes":  list(self.missing_safety_notes),
            "reason":                self.reason,
            "source":                self.source,
            "latency_ms":            int(self.latency_ms),
            "shape_ok":              bool(self.shape_ok),
            "tool_ok":               bool(self.tool_ok),
        }


def verifier_unavailable(reason: str = "timeout") -> Verification:
    """Safe default when the Verifier can't run (timeout, no API, disabled).

    Per §8.1: ``Verifier unavailable → serve response with confidence_band=low
    + banner "answer not independently verified"``.  The Orchestrator maps
    this to an ACCEPT verdict but downgrades confidence in the Response.
    """
    return Verification(
        action=VerdictAction.ACCEPT,
        grounded=True,
        safety_ok=True,
        reason=f"verifier_unavailable:{reason}",
        source="fallback",
    )


# ── FinalEvent (SSE) ────────────────────────────────────────────────────────

@dataclass
class FinalEvent:
    type: EventType
    payload: dict[str, Any]

    def to_dict(self) -> dict:
        return {"type": self.type.value, "payload": self.payload}


# ── Helpers ─────────────────────────────────────────────────────────────────

def fallback_plan(question: str, reason: str = "llm_unavailable") -> Plan:
    """Used when the Planner's LLM call / JSON parse fails twice.  See §7.1."""
    return Plan(
        intent=Intent.GENERAL,
        output_type=OutputType.TEXT,
        skill="general.md",
        confidence=0.3,
        tool_calls=[ToolCall(tool="retrieve_chunks", args={})],
        query_expansions=[question] if question else [],
        needs_clarification=False,
        clarification_question=None,
        source=f"fallback:{reason}",
        raw_question=question,
    )


def fallback_response(
    citations: list[Citation] | None = None,
    *,
    reason: str = "responder_unavailable",
) -> Response:
    """Safe fallback used when the Responder fails twice.  See §7.2.

    ``reason`` is one of the Phase R tags — ``responder_unavailable``
    (generic SDK failure), ``responder_max_tokens`` (output truncation),
    ``responder_api_error`` (non-rate-limit APIError), or
    ``responder_no_tool_use`` (no tool_use block / refusal).  It flows
    through to the orchestrator, which surfaces it as an
    ``EventType.ERROR`` with code ``llm_unavailable:<reason>`` so the
    UI can render ErrorBlock + Retry instead of the canned paragraph.
    """
    return Response(
        answer_text=(
            "I couldn't produce a verified answer for this question. "
            "Here are the pages I found that may be relevant."
        ),
        citations=list(citations or []),
        artifact_payload=None,
        safety_notes=[],
        confidence_band="low",
        unresolved=[reason],
        skill_used="fallback",
    )
