"""
Responder — Prompt B.

Given a :class:`Plan`, a :class:`Evidence` bundle, and the raw question,
the Responder produces a structured :class:`Response` by:

  1. Loading the skill markdown named by ``plan.skill`` (via
     :mod:`app.agents._skills`).
  2. Concatenating the house-style block + skill body into the system
     prompt.
  3. Rendering the evidence into a compact prompt-ready block.
  4. Invoking Claude Haiku through :func:`app.agents._llm.call_tool_use`
     with a tool_use schema that enforces the Response shape.
  5. Parsing the returned dict into a :class:`Response` dataclass,
     applying a single repair retry when the output is malformed, then
     falling back to a safe default.

The Responder does not call retrieval tools directly — all evidence
gathering belongs to the Retrieval Agent.  Keeping the concerns split
means the Responder's prompt is identical across skills up to the body
instructions.
"""

from __future__ import annotations

import logging
from typing import Any

from app.agents import _llm, _skills
from app.schemas.agent import (
    Citation,
    Evidence,
    EvidenceChunk,
    EvidenceDataHit,
    Plan,
    Response,
    fallback_response,
)

logger = logging.getLogger(__name__)


# ── Tool schema (enforces the Response dataclass shape) ─────────────────────

RESPONDER_TOOL: dict = {
    "name": "submit_response",
    "description": (
        "Submit the final grounded response. Call this exactly once after "
        "reasoning through the evidence."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "answer_text": {
                "type": "string",
                "description": "User-facing answer. Markdown allowed. Must cite every fact.",
            },
            "citations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "page":      {"type": "integer"},
                        "section":   {"type": "string"},
                        "chunk_id":  {"type": ["string", "null"]},
                        "source_tool": {"type": "string"},
                    },
                    "required": ["page", "section"],
                },
                "description": "One entry per fact in answer_text.",
            },
            "artifact_payload": {
                "type": ["object", "null"],
                "description": (
                    "Artifact-specific payload (calculator fields, configurator rows, "
                    "mermaid source, image path, card rows). Null for plain text answers."
                ),
            },
            "safety_notes": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Every verbatim safety callout included in the answer.",
            },
            "confidence_band": {
                "type": "string",
                "enum": ["high", "medium", "low"],
                "description": "high = fully grounded; medium = partial; low = thin evidence or fallback.",
            },
            "unresolved": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Facts the model could not ground in evidence.",
            },
        },
        "required": ["answer_text", "citations", "confidence_band"],
    },
}


# ── Evidence rendering ──────────────────────────────────────────────────────

def _render_chunk(c: EvidenceChunk) -> str:
    prefix = f"[chunk_id={c.chunk_id} page={c.page_number} section={c.section_heading!r}]"
    return f"{prefix}\n{c.text.strip()}"


def _render_data_hit(h: EvidenceDataHit) -> str:
    pages = ",".join(str(p) for p in h.source_pages)
    sections = "; ".join(h.source_sections)
    payload_kv = "; ".join(f"{k}={v}" for k, v in h.payload.items())
    return (
        f"[data_hit tool={h.tool} pages=[{pages}] sections=[{sections}] "
        f"file={h.data_file} v{h.data_version}]\n{payload_kv}"
    )


def render_evidence_block(evidence: Evidence, question: str) -> str:
    """
    Render the evidence as a deterministic prompt block.

    Order:
      1. DATA_HITS (authoritative, verbatim values)
      2. CHUNKS (retrieved text + figure chunks)
      3. TOOL_ERRORS (transparency about MISS / OUT_OF_RANGE so the
         Responder knows what was tried)
    """
    parts: list[str] = []
    if evidence.data_hits:
        parts.append("DATA_HITS (prefer these authoritative values):")
        for h in evidence.data_hits:
            parts.append(_render_data_hit(h))
        parts.append("")
    if evidence.chunks:
        parts.append("CHUNKS:")
        for c in evidence.chunks:
            parts.append(_render_chunk(c))
        parts.append("")
    if evidence.tool_errors:
        parts.append("TOOL_ERRORS (tools that tried but returned no data):")
        for e in evidence.tool_errors:
            parts.append(f"- {e.get('tool')}: {e.get('status')} {e.get('code','')}")
        parts.append("")
    parts.append(f"QUESTION: {question}")
    return "\n".join(parts)


# ── Response parsing ────────────────────────────────────────────────────────

def _coerce_citation(raw: Any, default_tool: str) -> Citation | None:
    if not isinstance(raw, dict):
        return None
    try:
        page = int(raw.get("page"))
    except (TypeError, ValueError):
        return None
    section = str(raw.get("section") or "")
    chunk_id = raw.get("chunk_id")
    if chunk_id is not None:
        chunk_id = str(chunk_id)
    return Citation(
        page=page,
        section=section,
        chunk_id=chunk_id,
        source_tool=str(raw.get("source_tool") or default_tool),
    )


def _parse_tool_output(raw: dict, skill_filename: str) -> Response | None:
    """Validate + coerce the tool_input dict into a :class:`Response`."""
    if not isinstance(raw, dict):
        return None
    answer_text = raw.get("answer_text")
    if not isinstance(answer_text, str) or not answer_text.strip():
        return None
    citations_raw = raw.get("citations") or []
    citations: list[Citation] = []
    for c in citations_raw:
        parsed = _coerce_citation(c, default_tool="retrieve_chunks")
        if parsed is not None:
            citations.append(parsed)

    confidence_band = str(raw.get("confidence_band", "medium")).lower()
    if confidence_band not in {"high", "medium", "low"}:
        confidence_band = "medium"

    artifact_payload = raw.get("artifact_payload")
    if artifact_payload is not None and not isinstance(artifact_payload, dict):
        artifact_payload = None

    safety_notes = [str(s) for s in (raw.get("safety_notes") or []) if s]
    unresolved   = [str(s) for s in (raw.get("unresolved") or []) if s]

    return Response(
        answer_text=answer_text,
        citations=citations,
        artifact_payload=artifact_payload,
        safety_notes=safety_notes,
        confidence_band=confidence_band,
        unresolved=unresolved,
        skill_used=skill_filename,
    )


# ── Public entry point ──────────────────────────────────────────────────────

def respond(plan: Plan, evidence: Evidence, *, hint: str | None = None) -> Response:
    """
    Produce a :class:`Response` for ``plan`` given ``evidence``.

    The LLM call goes through :mod:`app.agents._llm` so tests can inject
    a fake client and exercise the full pipeline offline.  On two
    consecutive parse/call failures we return :func:`fallback_response`
    citing whatever chunks we have, so the Orchestrator always has
    something to stream.

    ``hint`` is an optional string the Verifier produces on a REDO
    verdict (§8.2).  When set, it is appended to the user message so
    Claude can correct ungrounded / paraphrased content without losing
    the original evidence.
    """
    skill = _skills.get_skill(plan.skill) or _skills.default_skill()
    system_prompt = _skills.render_system_prompt(skill)

    user_message = render_evidence_block(evidence, plan.raw_question or "")
    if hint:
        user_message = (
            f"{user_message}\n\nVERIFIER HINT (address before submitting):\n{hint}"
        )

    # First attempt
    raw = _llm.call_tool_use(
        system=system_prompt,
        user=user_message,
        tool=RESPONDER_TOOL,
        max_tokens=skill.token_cap,
        temperature=0.2,
    )
    resp = _parse_tool_output(raw, skill.filename) if raw is not None else None
    if resp is not None:
        return resp

    # Repair retry — re-send with an explicit instruction.
    repair_user = (
        user_message
        + "\n\nYour previous response was not valid. "
          "Return ONLY the submit_response tool call with valid fields. "
          "answer_text must be non-empty and citations must be a list."
    )
    raw = _llm.call_tool_use(
        system=system_prompt,
        user=repair_user,
        tool=RESPONDER_TOOL,
        max_tokens=skill.token_cap,
        temperature=0.0,
    )
    resp = _parse_tool_output(raw, skill.filename) if raw is not None else None
    if resp is not None:
        return resp

    # Safe fallback — surface retrieved pages even when Claude is unavailable.
    logger.warning("Responder fell through to safe fallback for skill=%s", skill.filename)
    fallback_cites: list[Citation] = []
    for c in evidence.chunks[:6]:
        fallback_cites.append(Citation(
            page=c.page_number, section=c.section_heading,
            chunk_id=c.chunk_id, source_tool=c.source_tool,
        ))
    return fallback_response(citations=fallback_cites)
