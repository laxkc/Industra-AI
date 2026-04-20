"""Phase V-5 — Reasoning stage.

When ``plan.requires_reasoning`` is True the orchestrator runs this
between retrieval and the responder.  The reasoner asks Claude (via
``reasoning.md``) to think aloud about the evidence — what it shows,
what's worth emphasising, what's missing — returning a short
structured trace via tool_use.

The trace is forwarded to the responder via the existing ``hint``
kwarg so the final answer reflects the reasoning, and emitted as a
TOKEN event with ``payload.stage="reasoning"`` so the UI can display
it in a collapsible "Reasoning" row distinct from the main answer.

Failure modes degrade gracefully — when the LLM is unavailable or
returns garbage, the reasoner returns an empty trace and the
orchestrator continues straight to the responder.  No exceptions
escape this module.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from app.agents import _llm, _memory, _skills
from app.schemas.agent import Evidence, EvidenceChunk, Plan

logger = logging.getLogger(__name__)


# ── Tool schemas — discriminated on plan.expected_artifact_type (W-10) ─────
#
# Anthropic's tool_use has one schema per tool_call, so we can't express a
# discriminated union directly — we ship three distinct tools and pick the
# right one at reasoner entry based on ``plan.expected_artifact_type``.
# The responder's hint builder renders each scaffold into a
# ``REASONING_SCAFFOLD:`` block the responder materialises.

REASONER_TOOL: dict = {
    "name": "submit_reasoning",
    "description": (
        "Submit a short thinking trace before the final answer is drafted. "
        "Call exactly once.  Do NOT produce the final user-visible answer; "
        "leave the artifact (flowchart, table, card) to the responder."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "summary": {
                "type": "string",
                "description": "One-sentence TL;DR of what the answer should emphasise (≤ 40 words).",
            },
            "key_points": {
                "type": "array",
                "items": {"type": "string"},
                "description": "2–5 short bullets, ≤ 15 words each, of entities / attributes to cover.",
            },
        },
        "required": ["summary"],
    },
}


REASONER_TOOL_STRUCTURAL: dict = {
    "name": "submit_reasoning_structural",
    "description": (
        "Submit a structural-diagram thinking trace.  Call exactly once. "
        "List the components the final diagram will show (ids + display "
        "names + roles) and the labelled relationships between them "
        "(from → to, relationship verb).  Leave the Mermaid source itself "
        "to the responder — you're producing the scaffold, not the artifact."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "summary": {
                "type": "string",
                "description": "One-sentence TL;DR of what the structural diagram should show.",
            },
            "components": {
                "type": "array",
                "description": "4–12 components to include as nodes.  Every id must be short ASCII.",
                "items": {
                    "type": "object",
                    "properties": {
                        "id":   {"type": "string", "description": "Short ASCII node id (e.g. PS, WF, GN)."},
                        "name": {"type": "string", "description": "Display label shown on the node."},
                        "role": {"type": "string", "description": "Brief role description (≤ 6 words)."},
                    },
                    "required": ["id", "name"],
                },
            },
            "relationships": {
                "type": "array",
                "description": "Labelled directed edges between components.",
                "items": {
                    "type": "object",
                    "properties": {
                        "from": {"type": "string", "description": "Source component id."},
                        "to":   {"type": "string", "description": "Target component id."},
                        "verb": {"type": "string", "description": "Relationship verb (feeds / carries / returns / grounds / drives / senses / shields)."},
                    },
                    "required": ["from", "to", "verb"],
                },
            },
            "ordering_rationale": {
                "type": "string",
                "description": "Brief note on why the chosen topology matches the question (≤ 30 words).",
            },
        },
        "required": ["summary", "components", "relationships"],
    },
}


REASONER_TOOL_SPATIAL: dict = {
    "name": "submit_reasoning_spatial",
    "description": (
        "Submit a spatial-diagram thinking trace.  Call exactly once. "
        "Declare the coordinate frame, then list the entities with their "
        "described positions and geometric roles, plus any constraints "
        "(angles, distances, standoffs) the responder must honour.  Leave "
        "the SVG itself to the responder."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "summary": {
                "type": "string",
                "description": "One-sentence TL;DR of what the spatial diagram should show.",
            },
            "frame": {
                "type": "string",
                "description": (
                    "Coordinate frame as a short sentence: origin + axes. "
                    "Example: 'workpiece at origin on +X axis, +Y is up'."
                ),
            },
            "entities": {
                "type": "array",
                "description": "2–6 entities the diagram must depict.",
                "items": {
                    "type": "object",
                    "properties": {
                        "id":                  {"type": "string"},
                        "name":                {"type": "string"},
                        "position_described":  {"type": "string", "description": "Natural-language description of placement (≤ 12 words)."},
                        "geometric_role":      {"type": "string", "description": "What this entity contributes geometrically (≤ 8 words)."},
                    },
                    "required": ["id", "name", "position_described"],
                },
            },
            "constraints": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Angle / distance / standoff rules with verbatim values from evidence when provided.",
            },
        },
        "required": ["summary", "frame", "entities"],
    },
}


# ── Trace dataclass ─────────────────────────────────────────────────────────

@dataclass
class ReasoningTrace:
    """Result of the reasoning stage.

    ``source`` is ``"llm"`` when Claude returned a usable trace, else
    ``"rule"`` (the no-op fallback).  ``is_empty`` is the canonical
    "no reasoning happened" check used by the orchestrator.

    Phase W-4 (v2 I-2) — ``skipped_reason`` names *why* the trace
    ended up empty when it did:

      * ``"thin_evidence"`` — reasoner saw ``evidence.is_thin()`` and
        refused to invent (skill contract).
      * ``"skill_missing"`` — ``reasoning.md`` isn't loaded.
      * ``"llm_error"``     — ``_llm.call_tool_use`` raised.
      * ``"llm_no_tool_use"`` — LLM returned no usable tool_input.
      * ``None``            — the reasoner either ran successfully
        (``source="llm"``) or has not yet been invoked.

    Previously an empty trace was indistinguishable from "stage never
    ran."  W-4 restores that distinction so the orchestrator can emit
    a TOKEN event with the right diagnostic tag, and the eval can
    alert when any specific skip reason rises.
    """
    summary: str = ""
    key_points: list[str] = field(default_factory=list)
    source: str = "rule"
    elapsed_ms: int = 0
    skipped_reason: str | None = None
    # Phase W-10 — per-subtype scaffold, populated when the reasoner
    # ran a diagram-specific tool call.  ``scaffold_schema`` names
    # which variant is populated:
    #   * ``"default"``    — ``scaffold`` is None; use ``summary`` +
    #     ``key_points`` (the legacy shape).
    #   * ``"structural"`` — ``scaffold`` carries ``{components[],
    #     relationships[], ordering_rationale}``.
    #   * ``"spatial"``    — ``scaffold`` carries ``{frame, entities[],
    #     constraints[]}``.
    # The responder materialises the scaffold into an artifact; the
    # verifier (W-11+) cross-checks that every entity / relationship
    # survived into the final payload.
    scaffold: dict | None = None
    scaffold_schema: str = "default"
    # Phase Y-9 — count of memory-tool rounds Claude ran through
    # the reasoner's multi-turn loop.  Always 0 when the Claude-tool
    # flag is off or the reasoner took the one-shot path.
    tool_calls_count: int = 0

    @property
    def is_empty(self) -> bool:
        # Scaffolds count as non-empty even when ``summary`` is blank —
        # a populated structural / spatial trace is still useful work.
        if self.scaffold and self.scaffold_schema != "default":
            return False
        return not self.summary.strip() and not self.key_points

    def to_dict(self) -> dict:
        return {
            "summary":         self.summary,
            "key_points":      list(self.key_points),
            "source":          self.source,
            "elapsed_ms":      int(self.elapsed_ms),
            "skipped_reason":  self.skipped_reason,
            "scaffold":        self.scaffold,
            "scaffold_schema": self.scaffold_schema,
            "tool_calls_count": int(self.tool_calls_count),
        }

    def to_hint(self) -> str:
        """Render the trace as a hint block the responder appends to
        its user message.  Default schema uses the legacy
        ``REASONING:`` + ``KEY_POINTS:`` header; structural / spatial
        emit a ``REASONING_SCAFFOLD:`` block the responder's subtype
        directive teaches the LLM to materialise.

        Returns "" when empty so callers can early-out.
        """
        if self.is_empty:
            return ""
        if self.scaffold_schema == "structural" and self.scaffold:
            return _render_structural_scaffold_hint(self.summary, self.scaffold)
        if self.scaffold_schema == "spatial" and self.scaffold:
            return _render_spatial_scaffold_hint(self.summary, self.scaffold)
        # Default shape.
        lines = [f"REASONING: {self.summary.strip()}"]
        if self.key_points:
            lines.append("KEY_POINTS:")
            for kp in self.key_points:
                lines.append(f"- {kp.strip()}")
        return "\n".join(lines)


def _render_structural_scaffold_hint(summary: str, scaffold: dict) -> str:
    lines = [
        "REASONING_SCAFFOLD: structural",
        f"SUMMARY: {summary.strip() or '(none)'}",
    ]
    components = scaffold.get("components") or []
    if components:
        lines.append("COMPONENTS:")
        for c in components:
            cid = str(c.get("id", "")).strip()
            name = str(c.get("name", "")).strip()
            role = str(c.get("role", "")).strip()
            row = f"- {cid}: {name}"
            if role:
                row += f" — {role}"
            lines.append(row)
    relationships = scaffold.get("relationships") or []
    if relationships:
        lines.append("RELATIONSHIPS:")
        for r in relationships:
            lines.append(
                f"- {r.get('from', '')} --|{r.get('verb', '')}|--> {r.get('to', '')}"
            )
    rationale = str(scaffold.get("ordering_rationale") or "").strip()
    if rationale:
        lines.append(f"RATIONALE: {rationale}")
    return "\n".join(lines)


def _render_spatial_scaffold_hint(summary: str, scaffold: dict) -> str:
    lines = [
        "REASONING_SCAFFOLD: spatial",
        f"SUMMARY: {summary.strip() or '(none)'}",
        f"FRAME: {str(scaffold.get('frame', '')).strip() or '(unset)'}",
    ]
    entities = scaffold.get("entities") or []
    if entities:
        lines.append("ENTITIES:")
        for e in entities:
            eid = str(e.get("id", "")).strip()
            name = str(e.get("name", "")).strip()
            pos = str(e.get("position_described", "")).strip()
            geom = str(e.get("geometric_role", "")).strip()
            row = f"- {eid}: {name} @ {pos}"
            if geom:
                row += f" ({geom})"
            lines.append(row)
    constraints = scaffold.get("constraints") or []
    if constraints:
        lines.append("CONSTRAINTS:")
        for c in constraints:
            if isinstance(c, str) and c.strip():
                lines.append(f"- {c.strip()}")
    return "\n".join(lines)


# Phase W-4 note: there is no shared "_EMPTY_TRACE" sentinel anymore
# because every empty trace now carries a specific ``skipped_reason``.
# Allocating per call is cheap (tiny dataclass) and the distinct
# identity makes tests easier to reason about.


# ── Public entry point ──────────────────────────────────────────────────────

def _scaffold_schema_for(plan: Plan) -> str:
    """Return which scaffold schema applies to this plan.

    Phase W-10: diagram subtypes use subtype-specific scaffolds;
    everything else (including the legacy ``DIAGRAM`` umbrella while
    it's in deprecation) uses the default schema.
    """
    from app.schemas.agent import OutputType  # noqa: PLC0415
    ot = plan.expected_artifact_type
    if ot == OutputType.DIAGRAM_STRUCTURAL:
        return "structural"
    if ot == OutputType.DIAGRAM_SPATIAL:
        return "spatial"
    return "default"


def _parse_structural_scaffold(raw: dict) -> dict:
    """Defensive parse for the structural tool_input.  Drops malformed
    components / relationships so a partially-broken LLM response
    still produces a usable scaffold."""
    components: list[dict] = []
    for c in raw.get("components") or []:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "").strip()
        name = str(c.get("name") or "").strip()
        if not cid or not name:
            continue
        components.append({
            "id":   cid,
            "name": name,
            "role": str(c.get("role") or "").strip(),
        })
    relationships: list[dict] = []
    for r in raw.get("relationships") or []:
        if not isinstance(r, dict):
            continue
        frm = str(r.get("from") or "").strip()
        to = str(r.get("to") or "").strip()
        verb = str(r.get("verb") or "").strip()
        if not frm or not to or not verb:
            continue
        relationships.append({"from": frm, "to": to, "verb": verb})
    return {
        "components":          components,
        "relationships":       relationships,
        "ordering_rationale":  str(raw.get("ordering_rationale") or "").strip(),
    }


def _parse_spatial_scaffold(raw: dict) -> dict:
    entities: list[dict] = []
    for e in raw.get("entities") or []:
        if not isinstance(e, dict):
            continue
        eid = str(e.get("id") or "").strip()
        name = str(e.get("name") or "").strip()
        pos = str(e.get("position_described") or "").strip()
        if not eid or not name or not pos:
            continue
        entities.append({
            "id":                  eid,
            "name":                name,
            "position_described":  pos,
            "geometric_role":      str(e.get("geometric_role") or "").strip(),
        })
    constraints = [
        str(c).strip() for c in (raw.get("constraints") or [])
        if isinstance(c, str) and c.strip()
    ]
    return {
        "frame":       str(raw.get("frame") or "").strip(),
        "entities":    entities,
        "constraints": constraints,
    }


REASONER_TOOL_TURNS_MAX = 3


def reason(
    plan: Plan,
    evidence: Evidence,
    *,
    question: str = "",
    session_id: str | None = None,
) -> ReasoningTrace:
    """Run one reasoning round.

    Phase W-4: every early-return path carries a specific
    ``skipped_reason`` so the orchestrator can emit an observable
    TOKEN event even when no LLM round-trip happened.  Callers that
    want "did reasoning run at all" still use ``is_empty``.

    Phase W-10: the tool dispatched depends on
    ``plan.expected_artifact_type`` — diagram subtypes get
    discriminated-union tools (structural / spatial) that return a
    scaffold the responder materialises; everything else keeps the
    legacy ``{summary, key_points}`` tool.

    Phase Y-9: when ``SESSION_MEMORY_CLAUDE_TOOL_ENABLED`` is on AND
    a ``session_id`` is provided, the reasoner exposes the memory
    tool to Claude and runs a multi-turn loop (capped at
    ``REASONER_TOOL_TURNS_MAX`` rounds).  Memory-tool calls dispatch
    through ``_memory.execute_memory_tool_call``; terminal
    ``submit_reasoning*`` calls parse as scaffold.  When the flag is
    off, the reasoner stays one-shot (W-10 behaviour).
    """
    if evidence.is_thin():
        # Skill instructions say: don't invent — let the thin-evidence
        # clarify path take over.  Caller already handled that branch
        # but defend in depth.
        return ReasoningTrace(source="rule", skipped_reason="thin_evidence")

    skill = _skills.get_skill("reasoning.md")
    if skill is None:
        logger.warning("reasoning.md skill not found — skipping reasoning stage")
        return ReasoningTrace(source="rule", skipped_reason="skill_missing")

    system = _skills.render_system_prompt(skill)
    user = _build_reasoning_prompt(plan, evidence, question)
    cap = int(getattr(skill, "token_cap", 0) or 500)

    scaffold_schema = _scaffold_schema_for(plan)
    if scaffold_schema == "structural":
        terminal_tool = REASONER_TOOL_STRUCTURAL
    elif scaffold_schema == "spatial":
        terminal_tool = REASONER_TOOL_SPATIAL
    else:
        terminal_tool = REASONER_TOOL

    # Phase Y-9 — Claude-driven memory tool-loop when enabled.
    from app import config as _cfg  # noqa: PLC0415
    claude_memory_enabled = (
        _cfg.SESSION_MEMORY_CLAUDE_TOOL_ENABLED
        and bool(session_id)
    )
    if claude_memory_enabled:
        return _reason_with_memory_tool(
            system=system, user=user, cap=cap,
            terminal_tool=terminal_tool, scaffold_schema=scaffold_schema,
            session_id=session_id,
        )

    # Legacy one-shot path (W-10).
    t0 = time.monotonic()
    try:
        result = _llm.call_tool_use(
            system=system, user=user, tool=terminal_tool,
            max_tokens=cap, temperature=0.0,
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.exception("reasoner LLM call raised: %s", exc)
        return ReasoningTrace(source="rule", skipped_reason="llm_error",
                              elapsed_ms=int((time.monotonic() - t0) * 1000),
                              scaffold_schema=scaffold_schema)
    elapsed = int((time.monotonic() - t0) * 1000)

    return _parse_reasoning_result(result, scaffold_schema, elapsed, tool_calls_count=0)


def _parse_reasoning_result(
    result: Any, scaffold_schema: str, elapsed_ms: int,
    *, tool_calls_count: int,
) -> ReasoningTrace:
    """Shared parser for one-shot + multi-turn paths — takes the
    raw ``submit_reasoning*`` tool_input dict and builds a
    ``ReasoningTrace``."""
    if not isinstance(result, dict):
        return ReasoningTrace(
            source="rule", elapsed_ms=elapsed_ms,
            skipped_reason="llm_no_tool_use",
            scaffold_schema=scaffold_schema,
            tool_calls_count=tool_calls_count,
        )

    summary = str(result.get("summary") or "").strip()
    raw_kp = result.get("key_points") or []
    key_points = [str(s).strip() for s in raw_kp if isinstance(s, str) and s.strip()]

    scaffold: dict | None = None
    if scaffold_schema == "structural":
        scaffold = _parse_structural_scaffold(result)
    elif scaffold_schema == "spatial":
        scaffold = _parse_spatial_scaffold(result)

    return ReasoningTrace(
        summary=summary, key_points=key_points,
        source="llm", elapsed_ms=elapsed_ms,
        scaffold=scaffold, scaffold_schema=scaffold_schema,
        tool_calls_count=tool_calls_count,
    )


def _reason_with_memory_tool(
    *,
    system: str,
    user: str,
    cap: int,
    terminal_tool: dict,
    scaffold_schema: str,
    session_id: str,
) -> ReasoningTrace:
    """Phase Y-9 — multi-turn tool loop.

    Exposes both ``memory`` and the terminal ``submit_reasoning*``
    tool to Claude with ``tool_choice=auto``.  Each iteration:

      1. Call Claude with current message history + tools.
      2. Inspect content_blocks.
         * If a ``tool_use`` with ``name=memory`` appears → dispatch
           to :func:`_memory.execute_memory_tool_call`, append the
           tool_result as a user message, loop.
         * If a ``tool_use`` with ``name=submit_reasoning*`` appears
           → extract input as the scaffold, finish.
         * Otherwise (plain text / no tool_use) → give up.
      3. Cap iterations at ``REASONER_TOOL_TURNS_MAX`` — exceed
         returns an empty trace with ``skipped_reason="tool_loop_exceeded"``.

    Never raises — swallows client errors into a skipped trace.
    """
    t0 = time.monotonic()
    messages: list[dict] = [{"role": "user", "content": user}]
    tools = [_memory.MEMORY_TOOL, terminal_tool]
    tool_calls_count = 0

    for iteration in range(REASONER_TOOL_TURNS_MAX):
        try:
            resp = _llm.call_messages(
                system=system, messages=messages, tools=tools,
                max_tokens=cap, temperature=0.0,
            )
        except Exception as exc:  # pragma: no cover — defensive
            logger.exception("reasoner messages_call raised: %s", exc)
            return ReasoningTrace(
                source="rule", skipped_reason="llm_error",
                elapsed_ms=int((time.monotonic() - t0) * 1000),
                scaffold_schema=scaffold_schema,
                tool_calls_count=tool_calls_count,
            )

        if not resp.ok:
            # Client doesn't support messages_call — degrade
            # gracefully to an empty trace so the orchestrator can
            # proceed without the reasoning stage.
            return ReasoningTrace(
                source="rule", skipped_reason="messages_call_unsupported",
                elapsed_ms=int((time.monotonic() - t0) * 1000),
                scaffold_schema=scaffold_schema,
                tool_calls_count=tool_calls_count,
            )

        # Find the first tool_use block — Claude may also emit text
        # blocks, which we ignore for scaffold parsing.
        tool_use_block = next(
            (b for b in resp.content_blocks if b.get("type") == "tool_use"),
            None,
        )
        if tool_use_block is None:
            # No tool_use at all — Claude emitted plain prose.
            return ReasoningTrace(
                source="rule", skipped_reason="llm_no_tool_use",
                elapsed_ms=int((time.monotonic() - t0) * 1000),
                scaffold_schema=scaffold_schema,
                tool_calls_count=tool_calls_count,
            )

        name = tool_use_block.get("name") or ""
        tool_input = tool_use_block.get("input") or {}
        tool_id = tool_use_block.get("id") or f"tu_{iteration}"

        if name == _memory.MEMORY_TOOL["name"]:
            tool_calls_count += 1
            result = _memory.execute_memory_tool_call(session_id, tool_input)
            is_error = not result.get("ok", False)
            # Append assistant message (verbatim) + tool_result user
            # message so the next round has context.
            messages.append({"role": "assistant", "content": resp.content_blocks})
            messages.append({"role": "user", "content": [{
                "type": "tool_result",
                "tool_use_id": tool_id,
                "is_error": is_error,
                "content": _serialise_tool_result(result),
            }]})
            continue

        if name == terminal_tool["name"]:
            elapsed = int((time.monotonic() - t0) * 1000)
            return _parse_reasoning_result(
                tool_input, scaffold_schema, elapsed,
                tool_calls_count=tool_calls_count,
            )

        # Unknown tool name — Claude chose something we didn't offer.
        return ReasoningTrace(
            source="rule", skipped_reason=f"unknown_tool:{name}",
            elapsed_ms=int((time.monotonic() - t0) * 1000),
            scaffold_schema=scaffold_schema,
            tool_calls_count=tool_calls_count,
        )

    # Exceeded iteration cap — Claude kept calling memory without
    # closing with submit_reasoning*.  Return an empty trace with a
    # specific skipped_reason so the orchestrator knows.
    return ReasoningTrace(
        source="rule", skipped_reason="tool_loop_exceeded",
        elapsed_ms=int((time.monotonic() - t0) * 1000),
        scaffold_schema=scaffold_schema,
        tool_calls_count=tool_calls_count,
    )


def _serialise_tool_result(result: dict) -> str:
    """Serialise the memory tool's result dict as a string so
    Claude's next-round prompt has a readable, compact payload."""
    import json as _json
    try:
        return _json.dumps(result, separators=(",", ":"))
    except Exception:  # pragma: no cover — defensive
        return str(result)


# ── Prompt construction ─────────────────────────────────────────────────────

# Limit how much evidence the reasoner sees — the skill body is short
# and reasoning isn't where we want long-context spend.  The responder
# still gets the full evidence pack.
_MAX_CHUNKS_FOR_REASONING = 6
_MAX_CHARS_PER_CHUNK = 360


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _render_chunk_short(c: EvidenceChunk) -> str:
    body = _truncate(c.text.strip(), _MAX_CHARS_PER_CHUNK)
    return f"[p.{c.page_number} {c.section_heading or ''}] {body}"


def _build_reasoning_prompt(plan: Plan, evidence: Evidence, question: str) -> str:
    parts: list[str] = []
    parts.append(f"INTENT: {plan.intent.value}")
    if plan.expected_artifact_type is not None:
        parts.append(f"EXPECTED_ARTIFACT: {plan.expected_artifact_type.value}")
    if plan.required_tool_names:
        parts.append("REQUIRED_TOOLS: " + ", ".join(sorted(plan.required_tool_names)))
    parts.append("")

    if evidence.data_hits:
        parts.append("DATA_HITS:")
        for h in evidence.data_hits:
            payload_kv = "; ".join(f"{k}={v}" for k, v in (h.payload or {}).items())
            parts.append(f"- {h.tool}: {payload_kv}")
        parts.append("")

    if evidence.chunks:
        parts.append("EVIDENCE:")
        for c in evidence.chunks[:_MAX_CHUNKS_FOR_REASONING]:
            parts.append(_render_chunk_short(c))
        parts.append("")

    parts.append(f"QUESTION: {question or plan.raw_question or ''}")
    return "\n".join(parts).strip()
