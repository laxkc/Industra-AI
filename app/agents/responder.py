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
from app.agents import output_agent as _oa
from app.schemas.agent import (
    Citation,
    Evidence,
    EvidenceChunk,
    EvidenceDataHit,
    Intent,
    OutputType,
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
                    "Artifact-specific payload whose shape is dictated by "
                    "OUTPUT_SHAPE in the user message. Examples:\n"
                    "  - flowchart / diagram → {content: '<mermaid source>'}\n"
                    "  - calculator → {current_amps, duty_cycle_percent, welding_minutes, rest_minutes, input_voltage, process}\n"
                    "  - configurator → {process, input_voltage, welding_current_amps:[lo,hi], wire_feed_speed_ipm:[lo,hi], gas_flow:{scfh_min, scfh_max}, consumable_type, machine_controlled?, note?}\n"
                    "  - card → {title, rows:[{label, value, unit?}]}\n"
                    "  - table → {title, columns:['<header>','<header>'], rows:[['<cell>','<cell>'], …]}  (row length = column count)\n"
                    "Null for plain text answers."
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


def render_evidence_block(
    evidence: Evidence,
    question: str,
    *,
    output_type: "OutputType | str | None" = None,
    intent: "Intent | str | None" = None,
) -> str:
    """
    Render the evidence as a deterministic prompt block.

    Order:
      1. OUTPUT_SHAPE (Phase S — tells Claude what to put in
         ``answer_text`` vs ``artifact_payload`` for this turn's
         OutputType).
      2. DATA_HITS (authoritative, verbatim values)
      3. CHUNKS (retrieved text + figure chunks)
      4. TOOL_ERRORS (transparency about MISS / OUT_OF_RANGE so the
         Responder knows what was tried)

    Parameters
    ----------
    output_type / intent
        When present, prepend an explicit output-shape directive so
        Claude can't misinterpret a flowchart request as a configurator
        (the shape the bare skill body used to assume).  Optional for
        back-compat with call sites that still pass positional args.
    """
    parts: list[str] = []
    shape = _render_output_shape_directive(output_type, intent)
    if shape:
        parts.append(shape)
        parts.append("")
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


def _render_output_shape_directive(
    output_type: "OutputType | str | None",
    intent: "Intent | str | None",
) -> str:
    """Phase S — per-``OutputType`` shape instructions.

    Without this the skill prompts (which were written for one default
    shape each, e.g. setup.md → configurator) silently disagree with
    the planner's decision when it picks a different OutputType for the
    same intent (setup → flowchart, say).  Claude sees a configurator-
    shaped system prompt + a flowchart-shaped request and produces
    something ``_parse_tool_output`` rejects.

    The directive is text-only so it can coexist with the existing
    skill prompts without requiring per-skill rewrites.  Each variant
    spells out what goes in ``answer_text`` and what (if anything)
    goes in ``artifact_payload``.
    """
    ot = output_type.value if hasattr(output_type, "value") else (output_type or "")
    intent_v = intent.value if hasattr(intent, "value") else (intent or "")
    if not ot:
        return ""

    header = f"OUTPUT_SHAPE: OutputType={ot}"
    if intent_v:
        header += f" · Intent={intent_v}"

    common = (
        "- `answer_text` is always required and non-empty.  Even when an "
        "artifact carries the main payload, `answer_text` MUST have a "
        "one-sentence summary (≤ 40 words) of what the artifact shows."
    )

    if ot == "flowchart":
        body = (
            "Return `artifact_payload` as an object with a single `content` "
            "string key: `{\"content\": \"flowchart TD; A[Step 1]-->B[Step 2]; ...\"}`.  "
            "Use `flowchart TD;` (top-down) with nodes labelled A, B, C… and "
            "step text in square brackets.  Keep it to 6–12 nodes, one action "
            "per node, imperative mood.  Do NOT use the `mermaid` key — only "
            "`content`.  Quote page numbers in `answer_text` for every cited step.\n"
            f"{common}"
        )
    elif ot in ("diagram", "diagram_structural"):
        # W-7: DIAGRAM and DIAGRAM_STRUCTURAL share the same Mermaid
        # directive until W-9 splits them with subtype-specific
        # guidance.  Structural = topology (components + relationships);
        # legacy DIAGRAM is treated as structural for backward compat.
        body = (
            "Return `artifact_payload` as an object with a single `content` "
            "string key: `{\"content\": \"graph LR; ...\"}`.  Use `graph LR` / "
            "`graph TD` as appropriate; reference parts of the machine verbatim "
            "from the manual.  Do NOT use the `mermaid` key — only `content`.\n"
            f"{common}"
        )
    elif ot == "diagram_spatial":
        # W-7 stub: spatial diagrams emit inline SVG.  W-9 extends
        # this with coordinate-frame guidance, primitive allow-list,
        # and label-placement rules; for now we hand Claude a minimal
        # directive so the subtype round-trips end-to-end.
        body = (
            "Return `artifact_payload` as an object with a single `content` "
            "string key carrying a self-contained inline SVG document: "
            "`{\"content\": \"<svg viewBox='0 0 400 300' xmlns='http://www.w3.org/2000/svg'>…</svg>\"}`.  "
            "The SVG must have an explicit `viewBox`, at least one `<text>` "
            "label, and no external references (no `<image href>`, no "
            "`<script>`).  Label every visible component by name.\n"
            f"{common}"
        )
    elif ot == "calculator":
        body = (
            "Put the computed result in `artifact_payload` with the keys "
            "documented by the `run_calculator` tool — e.g. "
            "`{current_amps, duty_cycle_percent, welding_minutes, "
            "rest_minutes, input_voltage, process, machine_model}`.  Quote "
            "every numeric value from a `data_hits[]` entry verbatim.\n"
            f"{common}"
        )
    elif ot == "configurator":
        body = (
            "Put the settings rows in `artifact_payload` with keys such as "
            "`{process, input_voltage, welding_current_amps:[lo,hi], "
            "wire_feed_speed_ipm:[lo,hi], gas_flow:{scfh_min, scfh_max}, "
            "consumable_type, machine_controlled?, note?}`.  If a value "
            "is machine-controlled per the manual, set `machine_controlled=true` "
            "and explain in `note` — never invent a number.\n"
            f"{common}"
        )
    elif ot == "card":
        body = (
            "Put the card body in `artifact_payload` with "
            "`{title, rows:[{label, value, unit?}]}`.  One row per fact.  "
            "Quote every value verbatim from evidence.\n"
            f"{common}"
        )
    elif ot == "table":
        body = (
            "Return `artifact_payload` as an object with three keys: "
            "`{\"title\": \"<≤ 60-char title>\", "
            "\"columns\": [\"<≤ 6 short headers>\"], "
            "\"rows\": [[\"<cell strings…>\"], …]}`.  "
            "Every row array MUST have exactly `len(columns)` entries — "
            "the backend drops misaligned rows.  Cells are plain strings; "
            "no markdown, no links.  Prefer 2–6 columns and 2–8 rows.  "
            "One row per compared entity; one column per attribute.  "
            "Do NOT use `{headers, data}`, `{table: [[...]]}`, or any "
            "other wrapping — only the three keys above.  `answer_text` "
            "is a ≤ 40-word prose summary of what the table shows.\n"
            f"{common}"
        )
    elif ot == "clarification":
        body = (
            "The turn is a clarification — `answer_text` is a short "
            "question asking what's missing; `artifact_payload` is null."
        )
    else:  # text and any unexpected variant
        body = (
            "Plain prose only.  `artifact_payload` is null.  Keep the answer "
            "concise and cite page numbers for every claim."
            "\n" + common
        )
    return header + "\n" + body


# ── Phase Z-6 — spec-render directive ──────────────────────────────────────
# When a task-specific diagram skill has a validated spec, we prepend
# the spec as a JSON block above the evidence block.  Claude's
# prompt-side contract (in ``diagram_connection.md``) says the spec
# is authoritative; the verifier (Z-7) enforces it after render.

def _render_spec_directive(spec, base_user_message: str) -> str:
    """Prepend a ``SPEC:\\n<JSON>`` block above the existing evidence
    block in the user message.  ``spec`` must be a Pydantic model
    with ``model_dump``.  Never raises — bad shapes fall through to
    an empty prepend and the responder continues without the block.
    """
    try:
        import json  # noqa: PLC0415
        dump = spec.model_dump(mode="json")
        payload = json.dumps(dump, indent=2, default=str)
    except Exception:  # pragma: no cover — defensive
        return base_user_message
    return (
        f"SPEC (authoritative — render this verbatim, do not invent):\n"
        f"```json\n{payload}\n```\n\n{base_user_message}"
    )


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
    """Validate + coerce the tool_input dict into a :class:`Response`.

    Phase S: when Claude produces a valid ``artifact_payload`` (e.g. a
    Mermaid flowchart source) but leaves ``answer_text`` empty, we
    synthesise a stub summary instead of rejecting the response.  The
    old strict check was dropping legitimate flowchart/diagram answers
    into the responder's fallback path even though the artifact was
    perfectly renderable.
    """
    if not isinstance(raw, dict):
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

    answer_text_raw = raw.get("answer_text")
    answer_text = answer_text_raw.strip() if isinstance(answer_text_raw, str) else ""

    # Neither prose nor artifact → genuine bad output, reject.
    if not answer_text and not artifact_payload:
        return None

    # Artifact present but prose missing — accept, synthesise a stub
    # summary so downstream CitedMarkdown has something to render
    # beneath the artifact slot.  The frontend also has its own empty-
    # fallback pill (Phase P §Phase-4) but a useful stub is better.
    if not answer_text and artifact_payload:
        answer_text = "See the artifact below for the detailed answer."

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
    # ── Phase Z-6 — spec-render ladder (pre-Claude dispatch) ────────────
    # When ``plan.skill`` is spec-backed (connection / setup / technique),
    # try to build a validated :class:`DiagramSpec` and choose the
    # render path based on its confidence.  Falls through to the
    # skill's ``fallback_skill`` when the spec is absent / invalid /
    # below the confidence floor, so the turn never errors on a spec
    # miss — it just loses the deterministic guarantee.
    diagram_spec = None
    degraded = False
    skill_filename = plan.skill
    if _oa.is_spec_backed_skill(plan.skill):
        from app import config as _cfg  # noqa: PLC0415
        contract = _oa.contract_for(plan.matched_rule)
        spec = _oa.build_diagram_spec(plan, evidence)
        min_conf = float(contract.min_spec_confidence or _cfg.DIAGRAM_SPEC_CONFIDENCE_MIN)
        degraded_floor = float(_cfg.DIAGRAM_SPEC_CONFIDENCE_DEGRADED)
        fallback = contract.fallback_skill
        use_spec = False

        # Phase Z-13 — dedicated ``spec.build`` logger.  One INFO line
        # per spec-build attempt, keyed to the skill so the log
        # ingester can roll up per-kind stats (docs/api.md §10).
        _build_log = logging.getLogger("spec.build")
        _validate_log = logging.getLogger("spec.validate")

        if spec is None:
            _build_log.info(
                "skill=%s built=False reason=builder_returned_none",
                plan.skill,
            )
        elif _cfg.DIAGRAM_SPEC_VALIDATION_ENABLED:
            retrieved_pages = {c.page_number for c in evidence.chunks}
            vr = _oa.validate_spec(spec, retrieved_pages=retrieved_pages)
            _validate_log.info(
                "skill=%s kind=%s ok=%s failures=%d first_code=%s",
                plan.skill, spec.kind, vr.ok, len(vr.failures),
                vr.failures[0].code if vr.failures else None,
            )
            if vr.ok:
                # Validation passed — gate on confidence band.
                if spec.confidence < degraded_floor:
                    _build_log.info(
                        "skill=%s kind=%s built=True conf=%.3f reason=confidence_below_floor",
                        plan.skill, spec.kind, spec.confidence,
                    )
                elif spec.confidence < min_conf:
                    diagram_spec = spec
                    degraded = True
                    use_spec = True
                    _build_log.info(
                        "skill=%s kind=%s built=True conf=%.3f band=degraded",
                        plan.skill, spec.kind, spec.confidence,
                    )
                else:
                    diagram_spec = spec
                    use_spec = True
                    _build_log.info(
                        "skill=%s kind=%s built=True conf=%.3f band=normal",
                        plan.skill, spec.kind, spec.confidence,
                    )
        else:
            # Validation flag off — trust the spec as-is when built.
            if spec.confidence < degraded_floor:
                _build_log.info(
                    "skill=%s kind=%s built=True conf=%.3f reason=confidence_below_floor",
                    plan.skill, spec.kind, spec.confidence,
                )
            elif spec.confidence < min_conf:
                diagram_spec = spec
                degraded = True
                use_spec = True
                _build_log.info(
                    "skill=%s kind=%s built=True conf=%.3f band=degraded (validation_off)",
                    plan.skill, spec.kind, spec.confidence,
                )
            else:
                diagram_spec = spec
                use_spec = True
                _build_log.info(
                    "skill=%s kind=%s built=True conf=%.3f band=normal (validation_off)",
                    plan.skill, spec.kind, spec.confidence,
                )

        if not use_spec and fallback:
            # Fall through to the generic skill so Claude still renders
            # something instead of erroring out on a bad spec.
            skill_filename = fallback
            _build_log.info(
                "skill=%s fallback=%s", plan.skill, fallback,
            )

    skill = _skills.get_skill(skill_filename) or _skills.default_skill()
    system_prompt = _skills.render_system_prompt(skill)

    user_message = render_evidence_block(
        evidence, plan.raw_question or "",
        output_type=plan.output_type, intent=plan.intent,
    )
    if diagram_spec is not None:
        user_message = _render_spec_directive(diagram_spec, user_message)
    if hint:
        user_message = (
            f"{user_message}\n\nVERIFIER HINT (address before submitting):\n{hint}"
        )

    # Phase Z-6 — attach the spec + degraded flag to every response we
    # return (normal, retry, fallback) so the verifier and trace see
    # them without the responder branching on return path.
    def _finalize(resp: Response) -> Response:
        if diagram_spec is not None:
            resp.diagram_spec = diagram_spec
            resp.degraded = degraded
        return resp

    def _effective_reason(result: "_llm.ToolCallResult", parsed_ok: bool) -> str:
        """Derive the precise failure tag for one attempt.

        When the LLM call succeeded (``TOOL_CALL_OK``) but ``_parse_tool_output``
        rejected the tool_use block's ``input`` (missing/empty
        ``answer_text``, wrong types, etc.), treat the attempt as
        ``bad_output`` — distinct from "no tool_use block at all" and
        from "max_tokens truncation".  Without this branch the
        fallback's ``reason_tag`` falls to the generic
        ``responder_unavailable`` and the frontend can't render a
        specific message.
        """
        if result.reason == _llm.TOOL_CALL_OK and not parsed_ok:
            return "responder_bad_output"
        return result.reason

    # First attempt — skill's declared token cap.
    result = _llm.call_tool_use_detailed(
        system=system_prompt,
        user=user_message,
        tool=RESPONDER_TOOL,
        max_tokens=skill.token_cap,
        temperature=0.2,
    )
    resp = _parse_tool_output(result.tool_input, skill.filename) if result else None
    if resp is not None:
        return _finalize(resp)

    # Phase R-2: if the first call truncated mid-tool_use, retry once
    # with a widened budget before falling through to the repair path.
    # Cap the widened budget at 2048 to protect downstream latency.
    last_reason = _effective_reason(result, parsed_ok=False)
    if result.truncated:
        widened = min(max(skill.token_cap * 3, 1200), 2048)
        result = _llm.call_tool_use_detailed(
            system=system_prompt,
            user=user_message,
            tool=RESPONDER_TOOL,
            max_tokens=widened,
            temperature=0.0,
        )
        resp = _parse_tool_output(result.tool_input, skill.filename) if result else None
        if resp is not None:
            return _finalize(resp)
        last_reason = _effective_reason(result, parsed_ok=False)

    # Repair retry — re-send with an explicit instruction.  Uses the
    # widened budget when the prior attempt truncated so the repair
    # pass doesn't truncate the same way.
    repair_user = (
        user_message
        + "\n\nYour previous response was not valid. "
          "Return ONLY the submit_response tool call with valid fields. "
          "answer_text must be non-empty and citations must be a list."
    )
    repair_max_tokens = (
        min(max(skill.token_cap * 3, 1200), 2048)
        if last_reason == _llm.TOOL_CALL_TRUNCATED
        else skill.token_cap
    )
    result = _llm.call_tool_use_detailed(
        system=system_prompt,
        user=repair_user,
        tool=RESPONDER_TOOL,
        max_tokens=repair_max_tokens,
        temperature=0.0,
    )
    resp = _parse_tool_output(result.tool_input, skill.filename) if result else None
    if resp is not None:
        return _finalize(resp)
    last_reason = _effective_reason(result, parsed_ok=False)

    # Safe fallback — surface retrieved pages even when Claude is
    # unavailable.  The reason tag tells the orchestrator (R-3) which
    # ``EventType.ERROR`` code to emit so the UI can show a useful
    # message instead of the canned paragraph.
    reason_tag = {
        _llm.TOOL_CALL_TRUNCATED:  "responder_max_tokens",
        _llm.TOOL_CALL_ERROR:      "responder_api_error",
        _llm.TOOL_CALL_NO_TOOLUSE: "responder_no_tool_use",
        "responder_bad_output":    "responder_bad_output",
    }.get(last_reason, "responder_unavailable")
    logger.warning(
        "Responder fell through to safe fallback for skill=%s reason=%s",
        skill.filename, reason_tag,
    )
    fallback_cites: list[Citation] = []
    for c in evidence.chunks[:6]:
        fallback_cites.append(Citation(
            page=c.page_number, section=c.section_heading,
            chunk_id=c.chunk_id, source_tool=c.source_tool,
        ))
    return _finalize(fallback_response(citations=fallback_cites, reason=reason_tag))
