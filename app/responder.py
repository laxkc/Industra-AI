"""Single-turn responder.

One question → detect intent → retrieve → skill call → suggest → done.

Flow:
    1. detect_intent: Claude classifies the question (setup / troubleshooting /
       question / diagram / unclear).
    2. If unclear → clarify_request: ask 1–2 questions, return early.
    3. Hybrid retrieval (session-scoped by document_id).
    4. Dispatch to the skill matching the detected intent.
    5. Call Claude Haiku with ``tool_use`` enforcing the Response shape.
    6. suggest_next: Claude emits 2–3 follow-up suggestions.
    7. Yield ``plan`` → ``evidence`` → ``token|artifact`` → ``suggestions`` → ``done``
       (or ``clarification`` → ``done`` on the unclear path, or ``error``).
    8. Return the ``TurnResult`` dataclass for persistence.

Chat history (last N turns) is injected into the user message as
``PRIOR_TURNS:`` so follow-ups resolve without a memory layer.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from app import claude, config as _cfg, skills
from app.artifact import normalise_artifact
from app.database import get_db
from app.retrieval import RetrievalResult, retrieve
from app.schemas.response import Citation, Response
from app.svg_normaliser import normalise_svg
from app.mermaid_normaliser import normalise_mermaid

logger = logging.getLogger(__name__)


# ── Intent → skill dispatch map ─────────────────────────────────────────────

_INTENT_TO_SKILL: dict[str, str] = {
    "setup":           "generate_steps.md",
    "troubleshooting": "troubleshoot_issue.md",
    "question":        "generate_answer.md",
    "diagram":         "generate_diagram.md",
    "safety":          "safety_answer.md",
    "calculator":      "generate_calculator.md",
    "configurator":    "generate_configurator.md",
    "flowchart":       "generate_flowchart.md",
}

_INTENT_TO_OUTPUT_TYPE: dict[str, str] = {
    "setup":           "text",
    "troubleshooting": "text",
    "question":        "text",
    "diagram":         "diagram_spatial",
    "safety":          "text",
    "calculator":      "calculator",
    "configurator":    "configurator",
    "flowchart":       "flowchart",
}

_VALID_INTENTS = frozenset(_INTENT_TO_SKILL) | {"unclear"}


# Phase C — chunk types each artifact skill needs to produce a valid
# artifact.  If retrieval returns NONE of these types for an artifact
# intent, the turn reroutes to the ``question`` intent to avoid a
# guaranteed R-5 failure + template fallback.  Non-artifact intents
# are not checked here.
_ARTIFACT_INTENT_REQUIRED_CHUNK_TYPES: dict[str, frozenset[str]] = {
    "configurator": frozenset({
        "table", "table_specs", "table_settings",
    }),
    "calculator": frozenset({
        "table", "table_specs", "table_settings",
    }),
    "flowchart": frozenset({
        "steps", "table_troubleshooting",
    }),
    # Diagram requires a figure or a wiring/polarity table for grounding.
    # Without a figure on the target page, Claude can only draw from
    # prose — low success rate.
    "diagram": frozenset({
        "figure", "table",
    }),
}


def _evidence_reroute_intent(
    intent: str,
    hits: "list",
) -> tuple[str, str | None]:
    """Phase C — if the original intent is an artifact intent but the
    top-K retrieval doesn't contain ANY of the chunk types that skill
    needs, reroute to ``question`` and return a reason string for
    observability.  Returns ``(final_intent, reroute_reason)`` where
    ``reroute_reason`` is ``None`` if no reroute happened.

    Scope: only artifact intents (configurator / calculator / diagram
    / flowchart).  Text intents pass through unchanged."""
    required = _ARTIFACT_INTENT_REQUIRED_CHUNK_TYPES.get(intent)
    if not required:
        return intent, None
    chunk_types_present = {h.chunk_type for h in hits[:10]}
    if chunk_types_present & required:
        return intent, None
    reason = f"no_{'_or_'.join(sorted(required))}_chunks"
    return "question", reason


# ── Tool schemas ─────────────────────────────────────────────────────────────

_INTENT_TOOL: dict = {
    "name": "classify_intent",
    "description": "Classify the user question into exactly one intent.",
    "input_schema": {
        "type": "object",
        "properties": {
            "intent": {
                "type": "string",
                "enum": [
                    "setup", "troubleshooting", "question",
                    "diagram", "safety",
                    "calculator", "configurator", "flowchart",
                    "unclear",
                ],
            },
        },
        "required": ["intent"],
    },
}

# Ranked-list intent variant.  Claude returns every intent it considered
# with a confidence; the dispatcher applies tie-break rules.  The
# legacy single-pick path uses ``_INTENT_TOOL`` above.
_INTENT_TOOL_V2: dict = {
    "name": "classify_intent",
    "description": (
        "Classify the user question into a ranked list of intents. "
        "``intents`` is the full enumeration the model considered, "
        "sorted primary-first by confidence.  ``primary_reason`` is "
        "a one-sentence explanation used only for telemetry."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "intents": {
                "type": "array",
                "minItems": 1,
                "maxItems": 6,
                "items": {
                    "type": "object",
                    "properties": {
                        "label": {
                            "type": "string",
                            "enum": [
                                "setup", "troubleshooting", "question",
                                "diagram", "safety",
                                "calculator", "configurator", "flowchart",
                                "unclear",
                            ],
                        },
                        "confidence": {
                            "type": "number",
                            "minimum": 0.0,
                            "maximum": 1.0,
                        },
                    },
                    "required": ["label", "confidence"],
                },
            },
            "primary_reason": {"type": "string"},
        },
        "required": ["intents"],
    },
}

_CLARIFY_TOOL: dict = {
    "name": "ask_clarification",
    "description": "Ask the user 1–2 targeted questions to resolve ambiguity.",
    "input_schema": {
        "type": "object",
        "properties": {
            "questions": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
                "maxItems": 2,
            },
        },
        "required": ["questions"],
    },
}

# Diagram planner schema.  Emits structured plan that
# ``generate_diagram.md`` consumes alongside evidence.  Flag-gated.
_DIAGRAM_PLAN_TOOL: dict = {
    "name": "submit_plan",
    "description": (
        "Submit the diagram plan.  Called exactly once.  Do NOT "
        "produce SVG — that's the renderer's job; emit only the "
        "structured plan (views / components / layout)."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "views": {
                "type": "array",
                "minItems": 1,
                "maxItems": 4,
                "items": {"type": "string"},
            },
            "components": {
                "type": "array",
                "minItems": 2,
                "maxItems": 20,
                "items": {"type": "string"},
            },
            "layout": {
                "type": "string",
                "enum": ["single", "row", "grid"],
            },
        },
        "required": ["views", "components", "layout"],
    },
}


_SUGGEST_TOOL: dict = {
    "name": "suggest_next_steps",
    "description": "Suggest 2–3 logical follow-up actions for the user.",
    "input_schema": {
        "type": "object",
        "properties": {
            "suggestions": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 2,
                "maxItems": 3,
            },
        },
        "required": ["suggestions"],
    },
}

_RESPONDER_TOOL: dict = {
    "name": "submit_response",
    "description": (
        "Submit the final grounded response. Call this exactly once after reading the evidence. "
        "Grounding rules: use only the provided evidence — never invent numbers, steps, or part names. "
        "Every numeric value must appear verbatim in an evidence chunk; always include units (A, V, ipm). "
        "Every factual claim needs a citation. "
        "Safety callouts (WARNING/DANGER/CAUTION/NOTE) must be quoted verbatim, never paraphrased. "
        "Use imperative mood for steps. If the evidence does not cover the question, set confidence_band=low."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "answer_text": {
                "type": "string",
                "description": "User-facing answer. Markdown allowed. Cite every fact with [N].",
            },
            "citations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "page":    {"type": "integer"},
                        "section": {"type": "string"},
                    },
                    "required": ["page", "section"],
                },
                "description": "One entry per cited fact.",
            },
            "artifact_type": {
                "type": "string",
                "enum": ["text", "flowchart", "diagram_structural", "diagram_spatial",
                         "calculator", "configurator", "card", "table"],
                "description": "Which output shape your answer uses. Default to 'text'.",
            },
            "artifact_payload": {
                "type": ["object", "null"],
                "description": (
                    "Null for plain text answers. For flowchart / diagram_* : "
                    "{content: '<mermaid or svg source>'}. "
                    "For calculator / configurator / card / table : the typed dict "
                    "documented in docs/api.md §6.6."
                ),
            },
            "confidence_band": {
                "type": "string",
                "enum": ["high", "medium", "low"],
            },
            "safety_notes": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Any verbatim safety callouts the answer includes.",
            },
        },
        "required": ["answer_text", "citations", "artifact_type", "confidence_band"],
    },
}

# Diagram-specific variant: artifact_type is locked to diagram_spatial and
# artifact_payload is required, so Claude cannot fall back to plain text.
_DIAGRAM_RESPONDER_TOOL: dict = {
    "name": "submit_response",
    "description": (
        "Submit the diagram response. Call this exactly once after reading the evidence. "
        "You MUST produce an inline SVG diagram — never plain text. "
        "Grounding rules: every component must appear in the evidence; "
        "never invent part names, pin numbers, or connections. "
        "If the scope is too large to draw in detail, produce a simplified high-level overview SVG."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "answer_text": {
                "type": "string",
                "description": "One sentence describing what the diagram shows.",
            },
            "citations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "page":    {"type": "integer"},
                        "section": {"type": "string"},
                    },
                    "required": ["page", "section"],
                },
            },
            "artifact_type": {
                "type": "string",
                "enum": ["diagram_spatial"],
                "description": "Always 'diagram_spatial' for this tool.",
            },
            "artifact_payload": {
                "type": "object",
                "description": (
                    "Required. Must be {\"content\": \"<svg viewBox=\\\"0 0 W H\\\" "
                    "xmlns=\\\"http://www.w3.org/2000/svg\\\">...</svg>\"}. "
                    "The <svg> root must carry a viewBox attribute. "
                    "Produce ONE <svg> root only. For multi-panel layouts use "
                    "<g transform=\\\"translate(x,y)\\\"> groups inside that root."
                ),
            },
            "confidence_band": {
                "type": "string",
                "enum": ["high", "medium", "low"],
            },
        },
        "required": ["answer_text", "citations", "artifact_type", "artifact_payload", "confidence_band"],
    },
}


# ── Intent detection ─────────────────────────────────────────────────────────

@dataclass
class IntentDecision:
    """Intent-detector output.

    ``primary`` is the chosen intent (post tie-break).  ``ranking``
    is every intent Claude considered, sorted primary-first; the
    dispatcher inspects positions 1–2 to decide whether to override
    the primary.  ``confidence`` is the primary's confidence before
    any tie-break; ``tiebroken`` is True when the dispatcher moved
    a diagram candidate ahead of the model's first pick.

    ``reason`` is an opaque string the model emitted for telemetry;
    the dispatcher never branches on it."""
    primary: str
    ranking: list[tuple[str, float]] = field(default_factory=list)
    confidence: float = 0.0
    tiebroken: bool = False
    reason: str = ""


def _build_intent_prompt(
    question: str, history: list[dict[str, str]] | None,
) -> str:
    """Build the user-side message for the intent-detector Claude
    call.  Shared between the legacy ``_detect_intent`` and v2 so
    the two paths converge on the same prompt."""
    if history:
        last = history[-1]
        return (
            f"PRIOR: Q: {last.get('question','')} "
            f"A: {last.get('answer','')[:200]}\n"
            f"NEW QUESTION: {question}"
        )
    return question


def _apply_intent_tiebreak(
    primary: str, ranking: list[tuple[str, float]], confidence: float,
) -> tuple[str, bool]:
    """When the primary's confidence is below the threshold AND
    ``diagram`` appears in positions 0–2 of the ranking, swap it
    into primary.  Handles the "show setup and explain wiring"
    class where the model's first pick is ``setup`` but the user
    explicitly asked for a visual.

    Returns ``(chosen_primary, tiebroken_flag)``."""
    if primary == "diagram":
        return primary, False
    if confidence >= _cfg.INTENT_V2_TIEBREAK_THRESHOLD:
        return primary, False
    top2 = [lbl for lbl, _ in ranking[:3] if lbl == "diagram"]
    if top2:
        return "diagram", True
    return primary, False


def _detect_intent_v2(
    question: str, history: list[dict[str, str]] | None = None,
) -> IntentDecision:
    """Ranked-list intent detection with tie-break."""
    skill = skills.get_skill("detect_intent.md")
    if skill is None:
        logger.warning("detect_intent.md missing — defaulting to 'question'")
        return IntentDecision(primary="question", confidence=0.0)

    result = claude.call_tool_use(
        system=skill.body_markdown,
        user=_build_intent_prompt(question, history),
        tool=_INTENT_TOOL_V2,
        max_tokens=200,   # ranked-list output is longer than v1
        temperature=0.0,
    )
    if not isinstance(result, dict):
        return IntentDecision(primary="question", confidence=0.0)

    raw_intents = result.get("intents") or []
    ranking: list[tuple[str, float]] = []
    for entry in raw_intents:
        if not isinstance(entry, dict):
            continue
        label = str(entry.get("label", "")).strip().lower()
        if label not in _VALID_INTENTS:
            continue
        try:
            conf = float(entry.get("confidence", 0.0))
        except (TypeError, ValueError):
            conf = 0.0
        # Clamp defensively — schema enforces [0,1] but Claude has
        # been known to produce out-of-range values.
        conf = max(0.0, min(1.0, conf))
        ranking.append((label, conf))

    if not ranking:
        # Model returned something but no valid intents survived the
        # filter — fall back to question, same as v1's else branch.
        return IntentDecision(primary="question", confidence=0.0)

    # Model may not have sorted; enforce primary-first by confidence.
    ranking.sort(key=lambda lc: -lc[1])
    primary_label, primary_conf = ranking[0]
    chosen, tiebroken = _apply_intent_tiebreak(
        primary_label, ranking, primary_conf,
    )

    return IntentDecision(
        primary=chosen,
        ranking=ranking,
        confidence=primary_conf,
        tiebroken=tiebroken,
        reason=str(result.get("primary_reason") or "").strip(),
    )


def _detect_intent(question: str, history: list[dict[str, str]] | None = None) -> str:
    """Route to v2 when ``INTENT_V2_ENABLED``; legacy single-string
    classifier otherwise.  Returns the legacy string shape so the
    caller doesn't change based on the flag."""
    if _cfg.INTENT_V2_ENABLED:
        return _detect_intent_v2(question, history).primary

    skill = skills.get_skill("detect_intent.md")
    if skill is None:
        logger.warning("detect_intent.md missing — defaulting to 'question'")
        return "question"
    result = claude.call_tool_use(
        system=skill.body_markdown,
        user=_build_intent_prompt(question, history),
        tool=_INTENT_TOOL,
        max_tokens=50,
        temperature=0.0,
    )
    if result is None:
        return "question"
    intent = str(result.get("intent", "question")).strip().lower()
    return intent if intent in _VALID_INTENTS else "question"


# ── Clarification ────────────────────────────────────────────────────────────

def _clarify(question: str) -> list[str]:
    skill = skills.get_skill("clarify_request.md")
    if skill is None:
        return ["Could you give more detail about what you're trying to accomplish?"]
    result = claude.call_tool_use(
        system=skill.body_markdown,
        user=question,
        tool=_CLARIFY_TOOL,
        max_tokens=150,
        temperature=0.0,
    )
    if result is None:
        return ["Could you give more detail about what you're trying to accomplish?"]
    questions = result.get("questions") or []
    return [str(q) for q in questions if q] or ["Could you give more detail?"]


# ── Diagram planner ──────────────────────────────────────────────────────────

def _plan_diagram(question: str, evidence_block: str) -> dict | None:
    """Call ``plan_diagram.md`` and return the structured plan, or
    ``None`` when the skill / model / schema misbehaved.  A ``None``
    return is not an error — the generate_diagram step continues
    without a PLAN block."""
    skill = skills.get_skill("plan_diagram.md")
    if skill is None:
        logger.warning("plan_diagram.md missing — skipping planner step")
        return None
    user = (
        f"QUESTION: {question}\n\n"
        f"EVIDENCE:\n{evidence_block or '(no relevant passages retrieved)'}"
    )
    result = claude.call_tool_use(
        system=skill.body_markdown,
        user=user,
        tool=_DIAGRAM_PLAN_TOOL,
        max_tokens=skill.token_cap,
        temperature=0.0,
    )
    if not isinstance(result, dict):
        return None

    # Defensive coercion — schema enforces shape but Haiku has been
    # known to return malformed values.  Drop the plan entirely if
    # the core fields aren't usable.
    views = result.get("views") or []
    components = result.get("components") or []
    layout = str(result.get("layout") or "single")
    if (
        not isinstance(views, list) or not views
        or not isinstance(components, list) or not components
        or layout not in ("single", "row", "grid")
    ):
        logger.warning("plan_diagram returned malformed plan: %r", result)
        return None

    return {
        "views":      [str(v) for v in views if v],
        "components": [str(c) for c in components if c],
        "layout":     layout,
    }


def _render_diagram_plan(plan: dict) -> str:
    """Format the plan dict as a compact text block for injection
    into the generate_diagram user prompt.  Deterministic for
    snapshot-test stability."""
    views = plan.get("views") or []
    comps = plan.get("components") or []
    layout = plan.get("layout") or "single"
    lines = [
        f"views: {', '.join(views)}",
        f"layout: {layout}",
        f"components ({len(comps)}):",
    ]
    for c in comps:
        lines.append(f"  - {c}")
    return "\n".join(lines)


# ── Suggestions ──────────────────────────────────────────────────────────────

@dataclass
class SuggestionContext:
    """Structured input for the suggestion skill.

    Packing intent + artifact_type + citations into the context lets
    the skill propose intent-aware follow-ups (e.g. "show duty-cycle
    chart" after a calculator answer) instead of generic copy."""
    question:      str
    answer_text:   str
    intent:        str
    artifact_type: str
    pages_cited:   list[int] = field(default_factory=list)
    top_section:   str = ""

    def render(self) -> str:
        """Format the context as a compact user prompt for Claude.

        Kept deterministic so regressions show up as trivial text-
        diffs in the skill's golden tests."""
        parts = [
            f"QUESTION: {self.question}",
            f"INTENT: {self.intent}",
            f"ARTIFACT_TYPE: {self.artifact_type}",
        ]
        if self.top_section:
            parts.append(f"TOP_SECTION: {self.top_section}")
        if self.pages_cited:
            parts.append(
                "PAGES_CITED: " + ", ".join(str(p) for p in self.pages_cited)
            )
        parts.append("")
        parts.append(f"ANSWER:\n{self.answer_text.strip()}")
        return "\n".join(parts)


def _suggest_next(ctx: "SuggestionContext | str") -> list[str]:
    """Return 0–3 follow-up suggestion strings.

    Accepts a :class:`SuggestionContext` for context-aware suggestions
    or a raw ``answer_text`` string for the lower-quality fallback
    path delegating to :func:`_suggest_next_from_text_only`."""
    if isinstance(ctx, str):
        return _suggest_next_from_text_only(ctx)

    skill = skills.get_skill("suggest_next.md")
    if skill is None:
        return []
    result = claude.call_tool_use(
        system=skill.body_markdown,
        user=ctx.render(),
        tool=_SUGGEST_TOOL,
        max_tokens=200,
        temperature=0.0,
    )
    if result is None:
        return []
    suggestions = result.get("suggestions") or []
    return [str(s) for s in suggestions if s]


def _suggest_next_from_text_only(answer_text: str) -> list[str]:
    """Legacy one-arg path kept for backward compatibility.  New
    callers should build a :class:`SuggestionContext` and pass that
    to :func:`_suggest_next` so the skill sees intent + artifact
    metadata."""
    skill = skills.get_skill("suggest_next.md")
    if skill is None:
        return []
    result = claude.call_tool_use(
        system=skill.body_markdown,
        user=answer_text,
        tool=_SUGGEST_TOOL,
        max_tokens=200,
        temperature=0.0,
    )
    if result is None:
        return []
    suggestions = result.get("suggestions") or []
    return [str(s) for s in suggestions if s]


# ── Evidence formatting ─────────────────────────────────────────────────────

_EVIDENCE_BUDGET_CHARS = 32_000

# Top-ranked hits that MUST land in the packed block even when the
# evidence budget is tight.  Set low enough that a single oversized
# chunk can't starve the top signal, high enough that queries whose
# answer spans 3–4 sections still get their core chunks.
_EVIDENCE_TOP_N = 4


@dataclass
class EvidencePack:
    """Output of :func:`_render_evidence` — the rendered block plus
    observability fields that the ``evidence`` SSE event surfaces.

    ``dropped_pages`` is the sorted set of source pages whose chunks
    didn't fit in the budget (so the UI's thinking trail can show
    "pages 18, 22 omitted — retrieval exceeded 32 KB").  ``included_count``
    / ``total_count`` diff out how many hits made it vs. how many the
    retriever handed us.
    """
    block:          str
    truncated:      bool
    included_count: int
    total_count:    int
    dropped_pages:  list[int]


def _format_hit(h: RetrievalResult) -> str:
    """Deterministic per-hit formatter.  Pulled out of
    :func:`_render_evidence` so the packer can weigh blocks against
    the budget without rebuilding the string."""
    prefix = f"[page={h.page_number} section={h.section_heading!r}]"
    return f"{prefix}\n{h.text.strip()}\n"


def _render_evidence(hits: list[RetrievalResult]) -> EvidencePack:
    """Priority-aware evidence packer.

    Pass 1 — always include the top ``_EVIDENCE_TOP_N`` hits by
    RRF score, even if that overshoots the budget a little.  These
    are the retriever's highest-confidence signals.

    Pass 2 — walk the remaining hits in RRF order, greedy-packing
    whichever still fit.  Ones that don't fit land on ``dropped_pages``
    so the UI can surface the omission.
    """
    if not hits:
        return EvidencePack(
            block="", truncated=False,
            included_count=0, total_count=0, dropped_pages=[],
        )

    # Retrieval already ranks by RRF descending, but sort defensively
    # so the packer's correctness doesn't depend on retrieval's
    # contract.  Stable sort preserves the retriever's chunk order
    # on ties (important for citation consistency across turns).
    ranked = sorted(hits, key=lambda h: -float(h.rrf_score))

    parts: list[str] = []
    used = 0
    included: set[str] = set()           # chunk_ids that made it in
    dropped_hits: list[RetrievalResult] = []

    # Pass 1 — top-N always.
    for h in ranked[:_EVIDENCE_TOP_N]:
        block = _format_hit(h)
        parts.append(block)
        used += len(block)
        included.add(h.chunk_id)

    # Pass 2 — greedy pack the rest.
    for h in ranked[_EVIDENCE_TOP_N:]:
        block = _format_hit(h)
        if used + len(block) > _EVIDENCE_BUDGET_CHARS:
            dropped_hits.append(h)
            continue
        parts.append(block)
        used += len(block)
        included.add(h.chunk_id)

    truncated = bool(dropped_hits)
    dropped_pages = sorted({h.page_number for h in dropped_hits})

    return EvidencePack(
        block="\n".join(parts),
        truncated=truncated,
        included_count=len(included),
        total_count=len(hits),
        dropped_pages=dropped_pages,
    )


# ── Event shape ──────────────────────────────────────────────────────────────

Event = dict[str, Any]


def _ev(kind: str, **payload: Any) -> Event:
    return {"type": kind, "payload": payload}


# ── Strict artifact-intent contract helpers ─────────────────────────────────

def _decode_escapes(text: str) -> str:
    """Decode literal escape sequences Claude sometimes emits inside
    ``answer_text`` when the model treats its own output as JSON.

    The model sometimes emits the two characters ``\\`` + ``n``
    between paragraphs instead of an actual newline; the frontend
    markdown renderer then prints them verbatim.  Targeted replacements
    only — not a generic ``unicode_escape`` decode (which would corrupt
    legitimate ``\\u00XX`` sequences).  Idempotent.
    """
    if not text or not isinstance(text, str):
        return text
    return (
        text
        .replace("\\n", "\n")
        .replace("\\t", "\t")
        .replace("\\r", "\r")
    )


# Schema field names that, when found in the form ``","fieldname":`` at the
# tail of ``answer_text``, indicate Claude wrote the rest of its tool_use
# payload INTO the answer text.  Matches the keys of ``_RESPONDER_TOOL`` /
# ``_DIAGRAM_RESPONDER_TOOL``.
_SCHEMA_LEAK_RE = re.compile(
    r'\s*\\?",\s*"(?:citations|artifact_type|artifact_payload|'
    r'confidence_band|safety_notes)"\s*:[\s\S]*$',
)


def _strip_schema_leak(text: str) -> tuple[str, bool]:
    """Detect + truncate the trailing schema-leak pattern Claude
    occasionally emits when it treats its own output as JSON.

    Pattern: ``...legitimate text","citations":[...],"artifact_type":...``
    The strip looks for the structural ``","fieldname":`` boundary
    where ``fieldname`` is one of the responder tool's own keys, and
    drops everything from there to end-of-string.

    Returns ``(cleaned_text, was_truncated)``.  Idempotent — running
    twice produces identical output.  Body text that legitimately
    contains words like ``"citations"`` won't false-positive because
    the regex requires the structural ``","key":`` prefix that prose
    never produces.
    """
    if not isinstance(text, str) or not text:
        return text, False
    cleaned = _SCHEMA_LEAK_RE.sub("", text)
    if cleaned == text:
        return text, False
    # Telemetry: emit one structured stdout line so log aggregation can
    # count drift without parsing turn_trace.
    print(
        '[prox:error] {"code":"answer_text_schema_leak",'
        f'"original_len":{len(text)},'
        f'"cleaned_len":{len(cleaned)},'
        '"source":"responder._strip_schema_leak"}'
    )
    return cleaned.rstrip(), True


# Section-heading sentinels that the ingestion chunker emits when the
# PDF page has no real heading.  These are placeholders — they should
# never reach the user as if they were legitimate section names.
_BLANK_SECTION_SENTINELS = frozenset({
    "untitled",
    "untitled section",
    "no section",
    "n/a",
    "",
})


def _normalise_section(section: str | None) -> str:
    """Replace ingestion-side placeholder section names with empty
    string so the frontend can render ``Page N`` cleanly instead of
    ``Page N · Untitled``.
    """
    if not section or not isinstance(section, str):
        return ""
    if section.strip().lower() in _BLANK_SECTION_SENTINELS:
        return ""
    return section.strip()


def _is_empty_content(canonical: Any) -> bool:
    """True when ``normalise_artifact`` produced a structurally empty
    result — an empty string for diagram/flowchart, an empty dict for
    calculator/configurator/card/table.  These would otherwise render
    as blank cards in the UI."""
    if canonical is None:
        return True
    if isinstance(canonical, str):
        return not canonical.strip()
    if isinstance(canonical, dict):
        return not canonical
    return False


def _extract_svg_from_payload(payload: Any) -> str:
    """Pull the SVG source string out of whatever shape Claude emitted.

    Claude sometimes returns ``artifact_payload`` as a plain string and
    sometimes as a dict wrapping the content under ``content`` / ``svg`` /
    ``source`` / ``xml``.  We return the raw string regardless of
    whether it looks like an SVG — the normaliser itself decides
    recoverability.  Returns ``""`` only when no string content is
    findable (e.g. payload is an empty dict)."""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        for key in ("content", "svg", "source", "xml"):
            v = payload.get(key)
            if isinstance(v, str) and v:
                return v
    return ""


def _extract_mermaid_from_payload(payload: Any) -> str:
    """Pull the Mermaid source string out of whatever shape Claude emitted.

    Same idea as ``_extract_svg_from_payload`` but the wrapper-key list
    differs: Mermaid drift tends to use ``content`` (per the skill prompt)
    or ``mermaid`` / ``source`` (when Claude ignores the instruction).
    The normaliser itself decides recoverability."""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        for key in ("content", "mermaid", "source"):
            v = payload.get(key)
            if isinstance(v, str) and v:
                return v
    return ""


# Keyword sets for flowchart-mode detection.  ``overview`` keywords win
# when both fire — broader requests should default to the safer (smaller)
# cap; the user can always drill in via a follow-up.
_OVERVIEW_KEYWORDS: tuple[str, ...] = (
    "all symptoms", "all troubleshooting", "every symptom", "every problem",
    "complete troubleshooting", "all categories", "all issues",
    "overview", "high level", "high-level", "summary",
)


def _detect_flowchart_mode(question: str) -> str:
    """Return ``"overview"`` for broad flowchart requests, ``"drill_down"``
    otherwise.  Used to pick the node-count cap the normaliser enforces."""
    q = (question or "").lower()
    if any(kw in q for kw in _OVERVIEW_KEYWORDS):
        return "overview"
    return "drill_down"


def _mermaid_retry_hint(repair_tags: list[str]) -> str:
    """Build a tag-aware hint for the widen-retry on flowchart intent.
    Different repair tags mean different LLM mistakes — the apostrophe
    hint won't help with a too-many-nodes failure."""
    base = (
        "\n\nIMPORTANT: the previous Mermaid flowchart was rejected by "
        "the backend normaliser. Fix the specific problem(s) below."
    )
    bullets: list[str] = []
    if any(t.startswith("unrecoverable:too_many_nodes") for t in repair_tags):
        bullets.append(
            "- Too many nodes. Cap is 14 for drill-down (single symptom) "
            "or 10 for overview (all symptoms). Summarise — do not "
            "expand every leaf. For overview mode, emit ONE first-check "
            "leaf per category, not a full diagnosis tree."
        )
    if any(t.startswith("unrecoverable:forbidden_shape") for t in repair_tags):
        bullets.append(
            "- Forbidden shape used. Use ONLY plain ``[label]`` / "
            "``{label}`` / ``(label)``. Do NOT use stadium ``([\"...\"])``, "
            "double-circle ``((...))``, or asymmetric ``>...]``."
        )
    if any(t.startswith("unrecoverable:dangling_reference") for t in repair_tags):
        bullets.append(
            "- A node id appeared as an edge target but was never "
            "declared. Every node referenced on the right side of an "
            "edge must be defined as its own line OR inline as "
            "``target[\"label\"]`` after the arrow."
        )
    if any(t.startswith("unrecoverable:duplicate_id") for t in repair_tags):
        bullets.append(
            "- Duplicate node id used in two declarations. Pick unique "
            "ids."
        )
    if any(t.startswith("escaped_label") or t.startswith("replaced_label") for t in repair_tags):
        bullets.append(
            "- Labels contained apostrophes / quotes / pipes that broke "
            "the lexer. Use ``do not`` instead of ``don't``; rephrase "
            "possessives (``Bird's Nest`` → ``Bird Nest``); replace "
            "any ``|`` inside labels with ``/``."
        )
    if not bullets:
        # Fall-through hint when none of the structured tags fired.
        bullets.append(
            "- Reduce labels under 60 characters; use plain shapes; "
            "avoid apostrophes and quotes inside labels."
        )
    return base + "\n" + "\n".join(bullets)


# Narrow hard-refusal set — phrases that unambiguously mean "I cannot
# help at all."  When Claude emits ``artifact_type="text"`` for a
# non-text intent AND the text leads with one of these, we accept it
# as a valid low-confidence answer (the user sees Claude's refusal,
# not a generic template).
_HARD_REFUSAL_PATTERNS = (
    "i cannot help",
    "i can't help",
    "outside my scope",
    "beyond the scope",
    "i don't have access",
    "i do not have access",
    "i am unable to",
    "i'm unable to",
)

# Minimum length (chars) for soft-accept of text responses on artifact
# intents.  Below this, the response is too thin to be useful; falls
# through to the templated fallback.
_SOFT_ACCEPT_MIN_CHARS = 150


def _is_hard_refusal(answer_text: str) -> bool:
    """True when ``answer_text`` starts with an unambiguous refusal.
    Narrow list — kept grep-friendly and false-positive-resistant."""
    if not answer_text:
        return False
    head = answer_text[:400].lower()
    return any(pat in head for pat in _HARD_REFUSAL_PATTERNS)


def _soft_accept_text_for_artifact(
    answer_text: str,
    citations: list,
) -> bool:
    """Phase A gate — accept Claude's text response for an artifact
    intent when it looks like a genuine degraded answer rather than
    silence.  Signals:

      1. Length >= _SOFT_ACCEPT_MIN_CHARS (rejects trivial stubs).
      2. At least one citation (grounds the text in the manual).
      3. Not a hard refusal (those accept via a different path).

    When all three hold, the text is treated as a valid low-confidence
    answer; the templated fallback is skipped.  Observability: callers
    log ``"R-5 soft-accepted text for {intent} (len=, cites=)"`` so
    dashboards can track how often the contract relaxes."""
    if not answer_text or len(answer_text) < _SOFT_ACCEPT_MIN_CHARS:
        return False
    if not citations:
        return False
    if _is_hard_refusal(answer_text):
        return False
    return True


def _artifact_failure_reason(*, artifact_type: str, raw_artifact: Any) -> str:
    """Map the concrete "why didn't we get an artifact" case to a
    stable reason code for the error event.  Ops dashboards filter
    on this string; keep it narrow and grep-friendly.

    Ordering matters — an artifact_type=="text" downgrade is a more
    actionable signal than ``payload_missing`` so we report it first
    even when ``raw_artifact`` is also None.  Claude typically drops
    the payload AND flips the type together when it gives up on the
    diagram contract."""
    if artifact_type == "text":
        return "artifact_type_text_for_nontext_intent"
    if raw_artifact is None:
        return "payload_missing"
    if isinstance(raw_artifact, dict) and not raw_artifact:
        return "payload_empty_dict"
    if isinstance(raw_artifact, str) and not raw_artifact.strip():
        return "payload_empty_string"
    return "normalise_returned_empty"


# ── Safety overlay helper ───────────────────────────────────────────────────
# Scan retrieved evidence for chunks whose section heading looks
# "safety-adjacent" OR whose text carries an explicit danger /
# warning / hazard token.  Trim the chunk to the first sentence-ish
# substring so the UI renders short callouts, not paragraphs.

# Section headings the manual uses for safety content.  Kept tiny
# + grep-friendly; broader matching happens via the keyword pass.
_SAFETY_SECTION_HINTS: tuple[str, ...] = (
    "safety", "hazard", "warning", "caution", "danger", "ppe",
)

# Hard-signal tokens in chunk text — case-insensitive.
_SAFETY_KEYWORDS: tuple[str, ...] = (
    "danger", "warning", "caution", "hazard", "shock", "arc flash",
    "fume", "ventilation", "ppe", "respirator", "burn",
    "explosion", "electrocut",
)

# Cap on overlay-extracted notes per turn — avoids drowning the UI
# in warnings when retrieval happens to surface the whole safety
# chapter.  The existing safety skill uses 3 as its soft cap.
_OVERLAY_MAX_NOTES: int = 3


def _overlay_safety(hits: list[RetrievalResult]) -> list[str]:
    """Return up to ``_OVERLAY_MAX_NOTES`` short safety callouts
    extracted from the retrieved chunks.  Pure text scan, no Claude
    call; runs in ~1 ms even on 10 chunks.

    Heuristic: a chunk qualifies when
      (a) its ``section_heading`` contains a safety hint token, OR
      (b) its ``text`` contains at least two safety-keyword tokens
          (one keyword is too noisy — any welding chunk mentions
          "burn" once).

    Each qualifying chunk contributes a single note — the first
    line of its text, trimmed to 200 chars.  The UI's warning card
    handles wrapping, so we keep the payload narrow.
    """
    notes: list[str] = []
    seen: set[str] = set()

    for h in hits or []:
        if len(notes) >= _OVERLAY_MAX_NOTES:
            break
        section = (h.section_heading or "").lower()
        text = (h.text or "")

        # (a) section-level match.
        section_hit = any(hint in section for hint in _SAFETY_SECTION_HINTS)

        # (b) keyword-density match: ≥ 2 safety keywords in the text.
        if not section_hit:
            text_lower = text.lower()
            hit_count = sum(1 for kw in _SAFETY_KEYWORDS if kw in text_lower)
            if hit_count < 2:
                continue

        # Build the note — first non-empty line, capped at 200 chars.
        for line in text.splitlines():
            line = line.strip()
            if not line or len(line) < 10:
                continue
            if len(line) > 200:
                line = line[:197].rstrip() + "…"
            key = line[:80]
            if key in seen:
                break
            seen.add(key)
            notes.append(line)
            break

    return notes


# ── Document-readiness + zero-hit guards ────────────────────────────────────

def _document_is_ready(document_id: str) -> bool:
    """True when the ``documents`` row exists and has reached the
    ``embedded`` status (ingestion finished).  Any earlier status
    (uploaded / parsing / chunking / …) fails this check — the
    chunks table is empty or partial and retrieval would return
    misleading results.

    Defensive: a DB error is treated as "not ready" rather than
    raising, so a Postgres blip doesn't 500 the user's turn.
    """
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT status FROM documents WHERE id = %s",
                (document_id,),
            ).fetchone()
    except Exception:
        logger.exception("document readiness lookup failed for %s", document_id)
        return False
    if not row:
        return False
    status = row["status"] if isinstance(row, dict) else row[0]
    return str(status) == "embedded"


def _no_evidence_response(question: str, document_id: str) -> Response:
    """Templated "nothing found" Response used when retrieval returns
    zero hits.  Stays out of Claude's hands so we can't hallucinate a
    value that isn't in the manual.  ``confidence_band="low"`` lets
    the frontend render the existing low-confidence styling."""
    _ = question, document_id   # reserved for a future "try rephrasing …" line
    return Response(
        answer_text=(
            "I couldn't find information about this in the uploaded "
            "document. Try rephrasing, or check whether the topic is "
            "covered in the manual."
        ),
        citations=[],
        artifact_payload=None,
        safety_notes=[],
        confidence_band="low",
        skill_used="generate_answer.md",
        intent="question",
    )


# ── Turn result for persistence ──────────────────────────────────────────────

@dataclass
class TurnResult:
    question: str
    session_id: str | None
    document_id: str | None
    intent: str
    skill_used: str
    evidence: list[RetrievalResult] = field(default_factory=list)
    was_truncated: bool = False
    response: Response | None = None
    events: list[Event] = field(default_factory=list)
    error: str | None = None
    # Which fallback layer produced the response.  ``"primary"`` for
    # normal success, ``"no_memory"`` when the no-memory fallback fired,
    # ``"template"`` when the deterministic template served the user.
    # Persisted as ``agent_source`` for ops dashboards.
    layer_used: str = "primary"


# ── Public entry point ───────────────────────────────────────────────────────

def answer_turn(
    question: str,
    *,
    session_id: str | None,
    document_id: str | None,
    history: list[dict[str, str]] | None = None,
    top_k: int = 10,
) -> TurnResult:
    """Run one turn end-to-end.

    Emits every event into ``result.events`` in order. The caller (router)
    streams ``result.events`` as SSE frames then persists ``result``.

    History items are ``{"question": str, "answer": str}`` from
    ``session_queries`` — most recent last. Capped at 4 by the caller.
    """
    intent = _detect_intent(question, history)
    skill_filename = _INTENT_TO_SKILL.get(intent, "generate_answer.md")

    result = TurnResult(
        question=question,
        session_id=session_id,
        document_id=document_id,
        intent=intent,
        skill_used=skill_filename if intent != "unclear" else "clarify_request.md",
    )

    result.events.append(_ev(
        "plan",
        intent=intent,
        output_type=_INTENT_TO_OUTPUT_TYPE.get(intent, "text"),
        skill=result.skill_used,
        confidence=1.0,
        source="responder",
        tool_calls=[],
        query_expansions=[],
        cautious_mode=False,
    ))

    # ── Unclear intent: ask for clarification and return early ───────────────
    if intent == "unclear":
        questions = _clarify(question)
        result.events.append(_ev("clarification", questions=questions))
        result.events.append(_ev("done", budget={}))
        return result

    # ── Document-required guard: must exist + be in 'embedded' status ───────
    # Two failure modes share this branch:
    #   * caller passed no document_id (frontend forgot to select one);
    #   * document_id doesn't resolve to a ``documents`` row OR the row
    #     hasn't reached ``embedded`` yet (still ingesting).
    # Both surface as ``no_document`` so the frontend renders the same
    # "select / finish uploading a document" toast.  A ``reason`` sub-field
    # distinguishes them for telemetry.
    if not document_id:
        result.error = "no_document"
        result.events.append(_ev(
            "error",
            code="no_document",
            reason="no_document_id",
            message="No document selected for this session.",
            retryable=False,
        ))
        result.events.append(_ev("done", budget={}))
        return result

    if not _document_is_ready(document_id):
        result.error = "no_document"
        result.events.append(_ev(
            "error",
            code="no_document",
            reason="document_not_embedded",
            message=(
                "The selected document isn't finished processing yet. "
                "Wait for ingestion to complete, then try again."
            ),
            retryable=True,
        ))
        result.events.append(_ev("done", budget={}))
        return result

    # ── Retrieve ─────────────────────────────────────────────────────────────
    try:
        hits = retrieve(question, document_id, top_k=top_k)
    except Exception as exc:
        logger.exception("retrieve raised: %s", exc)
        result.error = f"retrieve_failed: {exc}"
        result.events.append(_ev(
            "error",
            code="retrieve_failed",
            reason="retrieve_exception",
            message=str(exc),
            retryable=True,
        ))
        result.events.append(_ev("done", budget={}))
        return result

    result.evidence = hits
    pack = _render_evidence(hits)
    evidence_block = pack.block
    result.was_truncated = pack.truncated
    pages = sorted({h.page_number for h in hits})
    result.events.append(_ev(
        "evidence",
        chunks=len(hits),
        data_hits=0,
        pages=pages,
        data_pages=[],
        tool_errors=0,
        was_truncated=pack.truncated,
        # Observability — how many chunks made it into the prompt vs.
        # what retrieval handed us, plus dropped pages so the UI can
        # surface the omission.
        included_count=pack.included_count,
        total_count=pack.total_count,
        dropped_pages=pack.dropped_pages,
    ))

    # ── Phase C — evidence-aware intent reroute ─────────────────────────────
    # When the classified intent is an artifact intent but the evidence
    # contains none of the chunk types that skill needs, reroute to
    # ``question`` now.  Avoids a guaranteed R-5 failure + template
    # fallback downstream; the user gets a text answer grounded in the
    # chunks that DID retrieve.
    declared_intent = intent
    intent, reroute_reason = _evidence_reroute_intent(intent, hits)
    if reroute_reason:
        logger.info(
            "evidence-reroute: intent %s → %s (reason=%s)",
            declared_intent, intent, reroute_reason,
        )
        skill_filename = _INTENT_TO_SKILL.get(intent, "generate_answer.md")
        result.intent = intent
        result.skill_used = skill_filename

    # ── Zero-hit short-circuit: templated low-confidence answer ─────────────
    # Skip the Claude responder call entirely.  Saves a roundtrip on the
    # common "question out of scope for this document" case and prevents
    # the model hallucinating values that aren't in the manual.  The
    # clarification branch (unclear intent) is already handled above; this
    # path fires for well-formed queries whose subject simply isn't in
    # retrieval's corpus.
    if not hits:
        result.response = _no_evidence_response(question, document_id)
        payload = {
            "answer_text":     result.response.answer_text,
            "confidence_band": "low",
            "pages_cited":     [],
            "citations":       [],
            "unresolved":      [],
            "has_artifact":    False,
            "skill_used":      result.skill_used,
            "intent":          intent,
        }
        result.events.append(_ev("token", **payload))
        result.events.append(_ev("done", budget={}))
        return result

    # ── Build prompt ─────────────────────────────────────────────────────────
    skill = skills.get_skill(skill_filename) or skills.default_skill()
    system_prompt = skills.render_system_prompt(skill)

    user_parts: list[str] = []
    if history:
        user_parts.append("PRIOR_TURNS:")
        for h in history[-4:]:
            user_parts.append(f"Q: {h.get('question', '')}")
            user_parts.append(f"A: {h.get('answer', '')}")
        user_parts.append("")
    user_parts.append("EVIDENCE:")
    user_parts.append(evidence_block or "(no relevant passages retrieved)")
    user_parts.append("")
    user_parts.append(f"QUESTION: {question}")

    # Optional diagram planner.  When flag is on AND intent is diagram,
    # call ``plan_diagram.md`` first and inject its output into the
    # generate_diagram prompt as a ``PLAN:`` block.  Off by default —
    # adds one extra Claude call per diagram turn.
    diagram_plan: dict | None = None
    if _cfg.DIAGRAM_PLANNER_ENABLED and intent == "diagram":
        diagram_plan = _plan_diagram(question, evidence_block)
        if diagram_plan:
            user_parts.append("")
            user_parts.append("PLAN:")
            user_parts.append(_render_diagram_plan(diagram_plan))

    user_message = "\n".join(user_parts)

    # ── Claude answer call ───────────────────────────────────────────────────
    # Two retry layers compose here:
    #
    #   1. Primary retry — one extra attempt at the same budget when
    #      Claude returned ``None`` or an empty dict.  Same-budget so
    #      we don't conflate "busy upstream" with "output too long."
    #
    #   2. Diagram widen-retry — only fires on diagram intent when
    #      ``artifact_payload`` came back as None (Haiku's tell for
    #      "I hit max_tokens and dropped the field rather than
    #      truncate the SVG").  Doubles the budget, capped at 8000.
    #
    # The two layers cannot both fire on the same turn: if the
    # primary retry converted the response, the widen path inspects
    # the retry result; if the primary produced a usable dict the
    # retry skipped entirely.  Total Claude calls per turn: ≤ 2 for
    # non-diagram, ≤ 3 for diagram.
    responder_tool = _DIAGRAM_RESPONDER_TOOL if intent == "diagram" else _RESPONDER_TOOL

    # Per-call memory tool — instantiated once and reused across
    # primary + retry paths so all attempts see the same memory state.
    # When the master flag is off we skip the tool-loop entirely.
    memory_tool = None
    system_prompt_for_memory = system_prompt   # base + memory guidance, used by Layer 1
    if _cfg.MEMORY_TOOL_ENABLED and _cfg.SESSION_MEMORY_READ_ENABLED:
        from app.memory_tool import SessionMemoryTool
        memory_tool = SessionMemoryTool(
            session_id, _cfg.MEMORIES_DIR,
            writes_enabled=_cfg.SESSION_MEMORY_WRITE_ENABLED,
        )
        # Supplement the auto-injected MEMORY PROTOCOL with explicit
        # constraints that prevent iteration blow-up: cap memory ops
        # per turn, refuse silent overwrites on conflict, keep the
        # store to a single small file.
        system_prompt_for_memory = system_prompt + (
            "\n\nMEMORY GUIDANCE: Only write durable facts about the "
            "user's setup (welder model, voltage, materials), their "
            "preferences (answer style, diagram requests), and "
            "clarifications they've provided.  Do not write transient "
            "details, intermediate reasoning, the user's questions, "
            "or anything you can re-derive from the manual or "
            "PRIOR_TURNS.  At most THREE memory tool calls per turn — "
            "make every call count.  When you detect a conflict "
            "between memory and PRIOR_TURNS, do NOT silently overwrite: "
            "either ask the user to clarify or pick the more recent "
            "fact and proceed.  Keep memory to ONE small file per "
            "session; never create multiple files for variations of "
            "the same fact."
        )

    # Layer 1: primary path (memory-tool loop OR plain tool_use).
    # Layer 2: when Layer 1 returns None, fall back to plain tool_use
    # WITHOUT the memory tool registered — the user always gets a
    # Claude answer even if the memory loop is jammed.
    # Track which layer produced the response — used by the strict
    # artifact-intent contract guard and persisted as agent_source.
    layer_used = "primary"
    memory_loop_reason: str | None = None

    def _call_primary(max_tokens: int) -> dict | None:
        nonlocal memory_loop_reason
        if memory_tool is not None:
            result, reason = claude.call_tool_use_with_memory(
                system=system_prompt_for_memory,
                user=user_message,
                tool=responder_tool,
                memory_tool=memory_tool,
                max_tokens=max_tokens,
                temperature=0.0,
            )
            memory_loop_reason = reason
            return result
        return claude.call_tool_use(
            system=system_prompt,
            user=user_message,
            tool=responder_tool,
            max_tokens=max_tokens,
            temperature=0.0,
        )

    def _call_no_memory(max_tokens: int) -> dict | None:
        """Layer 2 — plain Claude call without the memory tool.  Used
        when the memory loop fails (cap exhausted, timeout, etc.) so
        the user still gets an answer based on PRIOR_TURNS + EVIDENCE."""
        return claude.call_tool_use(
            system=system_prompt,
            user=user_message,
            tool=responder_tool,
            max_tokens=max_tokens,
            temperature=0.0,
        )

    def _call(max_tokens: int) -> dict | None:
        return _call_primary(max_tokens)

    tool_input = _call(skill.token_cap)

    # Primary retry — one attempt when the first call produced
    # nothing usable.  A dict with ``answer_text`` is considered OK
    # even if other fields are empty; the widen path below handles
    # the "artifact_payload dropped" sub-case.
    def _is_usable(ti) -> bool:
        return isinstance(ti, dict) and bool(ti)

    if not _is_usable(tool_input):
        logger.info("primary LLM call returned empty; retrying once")
        tool_input = _call(skill.token_cap)

    # Layer 2 fallback — primary memory-loop path failed (None) AND
    # the retry also failed.  If the memory tool was active, retry once
    # WITHOUT it: the user gets an answer based on EVIDENCE + PRIOR_TURNS,
    # missing only the durable-fact memory state.  Better than silence.
    if not _is_usable(tool_input) and memory_tool is not None:
        logger.warning(
            "Layer 2: memory-loop exhausted (reason=%s); retrying without memory",
            memory_loop_reason or "unknown",
        )
        tool_input = _call_no_memory(skill.token_cap)
        if _is_usable(tool_input):
            layer_used = "no_memory"
            logger.info("Layer 2 succeeded — answer served without memory access")

    # Diagram widen-retry — runs against whichever primary attempt
    # produced a usable dict (original or retry).
    if (
        intent == "diagram"
        and isinstance(tool_input, dict)
        and tool_input.get("artifact_payload") is None
    ):
        widened = min(max(skill.token_cap * 2, 4000), 8000)
        logger.info(
            "diagram responder dropped artifact_payload — widening to %d tokens",
            widened,
        )
        retry = _call(widened)
        if isinstance(retry, dict) and retry.get("artifact_payload") is not None:
            tool_input = retry

    # ── SVG normaliser (flag-gated) ─────────────────────────────────────────
    # Claude Haiku emits SVG via an HTML-lenient mental model — bare
    # ``&`` in text, unclosed tags, ``&nbsp;`` entities — all reject
    # by the frontend's strict XML parser.  Repair here before the
    # payload leaves the API.  Unrecoverable SVG triggers one more
    # retry with an XML-escape hint; the flag tracks the failure so
    # the strict-artifact-contract guard can emit a precise reason.
    svg_unrecoverable = False
    if (
        _cfg.SVG_NORMALISER_ENABLED
        and intent == "diagram"
        and isinstance(tool_input, dict)
    ):
        raw_svg = _extract_svg_from_payload(tool_input.get("artifact_payload"))
        if raw_svg:
            cleaned, tags = normalise_svg(raw_svg)
            if cleaned:
                # Stuff the cleaned SVG back so ``normalise_artifact``
                # downstream sees a well-formed document.
                tool_input["artifact_payload"] = {"content": cleaned}
                if tags:
                    logger.info(
                        "svg_normaliser repaired diagram (tags=%s)", tags,
                    )
            else:
                logger.warning(
                    "svg_normaliser could not parse diagram (tags=%s) — "
                    "retrying with XML-escape hint",
                    tags,
                )
                hint_user = (
                    user_message
                    + "\n\nIMPORTANT: the previous SVG failed XML validation "
                    "(reason: malformed markup).  Use ``&amp;`` instead of "
                    "``&`` in text content, close every tag explicitly "
                    "(e.g. ``<rect .../>``), and quote every attribute "
                    "value with double quotes."
                )
                retry_tokens = min(max(skill.token_cap * 2, 4000), 8000)
                retry = claude.call_tool_use(
                    system=system_prompt,
                    user=hint_user,
                    tool=responder_tool,
                    max_tokens=retry_tokens,
                    temperature=0.0,
                )
                if isinstance(retry, dict):
                    retry_svg = _extract_svg_from_payload(
                        retry.get("artifact_payload")
                    )
                    if retry_svg:
                        cleaned_retry, tags_retry = normalise_svg(retry_svg)
                        if cleaned_retry:
                            retry["artifact_payload"] = {
                                "content": cleaned_retry,
                            }
                            tool_input = retry
                            logger.info(
                                "svg_normaliser retry succeeded (tags=%s)",
                                tags_retry,
                            )
                        else:
                            svg_unrecoverable = True
                            logger.warning(
                                "svg_normaliser retry still unrecoverable "
                                "(tags=%s)", tags_retry,
                            )
                    else:
                        svg_unrecoverable = True
                else:
                    svg_unrecoverable = True

    # ── Mermaid normaliser (flag-gated) ─────────────────────────────────────
    # Sister block to the SVG normaliser above.  Same shape, different
    # artifact engine.  Claude Haiku emits Mermaid with bare apostrophes
    # in labels (``Bird's Nest``) and bare quotes that the lexer rejects
    # — frontend then renders a generic ``"Syntax error in text"``
    # tombstone.  Repair here before the payload leaves the API; on
    # unrecoverable failure, retry once with an apostrophe-rewrite hint.
    mermaid_unrecoverable = False
    if (
        _cfg.MERMAID_NORMALISER_ENABLED
        and intent == "flowchart"
        and isinstance(tool_input, dict)
    ):
        raw_mermaid = _extract_mermaid_from_payload(tool_input.get("artifact_payload"))
        if raw_mermaid:
            mode = _detect_flowchart_mode(question)
            cleaned, tags = normalise_mermaid(raw_mermaid, mode=mode)
            if cleaned:
                tool_input["artifact_payload"] = {"content": cleaned}
                if tags:
                    logger.info(
                        "mermaid_normaliser repaired flowchart "
                        "(mode=%s, tags=%s)", mode, tags,
                    )
            else:
                logger.warning(
                    "mermaid_normaliser could not parse flowchart "
                    "(mode=%s, tags=%s) — retrying with tag-aware hint",
                    mode, tags,
                )
                hint_user = user_message + _mermaid_retry_hint(tags)
                retry_tokens = min(max(skill.token_cap * 2, 4000), 8000)
                retry = claude.call_tool_use(
                    system=system_prompt,
                    user=hint_user,
                    tool=responder_tool,
                    max_tokens=retry_tokens,
                    temperature=0.0,
                )
                if isinstance(retry, dict):
                    retry_mermaid = _extract_mermaid_from_payload(
                        retry.get("artifact_payload")
                    )
                    if retry_mermaid:
                        cleaned_retry, tags_retry = normalise_mermaid(
                            retry_mermaid, mode=mode,
                        )
                        if cleaned_retry:
                            retry["artifact_payload"] = {
                                "content": cleaned_retry,
                            }
                            tool_input = retry
                            logger.info(
                                "mermaid_normaliser retry succeeded "
                                "(mode=%s, tags=%s)", mode, tags_retry,
                            )
                        else:
                            mermaid_unrecoverable = True
                            logger.warning(
                                "mermaid_normaliser retry still unrecoverable "
                                "(tags=%s)", tags_retry,
                            )
                    else:
                        mermaid_unrecoverable = True
                else:
                    mermaid_unrecoverable = True

    # Layer 3 — both Claude paths (with-memory + no-memory) returned None.
    # Synthesise a deterministic templated answer so the user always
    # sees a response.  Pure code path, no Claude call.  Confidence is
    # always "low"; the template includes an apology + retrieval bullets.
    if not tool_input:
        from app.responder_templates import build_template
        logger.warning(
            "Layer 3: both with-memory and no-memory calls failed; "
            "serving templated fallback (intent=%s)", intent,
        )
        tool_input = build_template(intent, question, hits)
        layer_used = "template"

    # ── Parse response ───────────────────────────────────────────────────────
    # ``_decode_escapes`` fixes literal "\n" → newline (model's JSON
    # self-escaping); ``_strip_schema_leak`` then truncates any
    # tail-of-string leak where Claude wrote the rest of its tool_use
    # payload INTO the answer text.
    raw_answer = str(tool_input.get("answer_text", "")).strip()
    answer_text, _ = _strip_schema_leak(_decode_escapes(raw_answer))
    confidence_band = str(tool_input.get("confidence_band", "medium")).strip().lower()
    safety_notes = [
        _strip_schema_leak(_decode_escapes(s))[0]
        for s in (tool_input.get("safety_notes") or [])
    ]
    artifact_type   = str(tool_input.get("artifact_type", "text")).strip().lower()
    raw_artifact    = tool_input.get("artifact_payload")

    citations: list[Citation] = []
    for c in tool_input.get("citations") or []:
        try:
            citations.append(Citation(
                page=int(c.get("page", 0)),
                # Normalise ingestion sentinels ("Untitled", "n/a", etc.)
                # to empty so the frontend renders ``Page N`` cleanly
                # instead of ``Page N · Untitled``.
                section=_normalise_section(c.get("section")),
                document_id=document_id,
            ))
        except Exception:
            continue

    artifact_obj: dict[str, Any] | None = None
    if artifact_type != "text" and raw_artifact is not None:
        canonical = normalise_artifact(artifact_type, raw_artifact)
        if canonical is not None and not _is_empty_content(canonical):
            artifact_obj = {
                "artifact_type": artifact_type,
                "content":       canonical,
                "title":         f"{artifact_type.replace('_', ' ').title()}",
            }

    # When the SVG/Mermaid normaliser flagged the payload as
    # unrecoverable, force the artifact path closed so the
    # strict-artifact-contract guard below emits a precise error
    # instead of shipping un-parseable bytes that would tombstone
    # on the frontend.
    if svg_unrecoverable or mermaid_unrecoverable:
        artifact_obj = None

    # ── Strict artifact-intent contract ─────────────────────────────────────
    # When the planner declared a non-text output type (diagram,
    # calculator, configurator, card, table) the responder MUST
    # produce a matching artifact.  A dropped / malformed
    # ``artifact_payload`` is rejected as a structured error event
    # rather than silently degrading to plain prose.
    # Safety / question / setup stay on the old "emit token when
    # artifact is absent" path — those intents legitimately answer
    # in prose.
    expected_output = _INTENT_TO_OUTPUT_TYPE.get(intent, "text")

    # Phase A — soft R-5 contract.  When Claude emitted
    # ``artifact_type="text"`` for a non-text intent, accept it as a
    # valid degraded answer if it looks useful (>= 150 chars AND at
    # least one citation AND not a hard refusal).  This replaces the
    # previous keyword-only check with a content-quality gate, so
    # Claude's genuine attempts to answer with scattered evidence are
    # preserved rather than silently discarded.
    if (
        expected_output != "text"
        and artifact_type == "text"
        and artifact_obj is None
        and layer_used != "template"
    ):
        if _is_hard_refusal(answer_text):
            logger.info(
                "hard refusal detected (intent=%s) — promoting text to "
                "valid low-confidence answer", intent,
            )
            expected_output = "text"
            layer_used = "text_degraded"
            confidence_band = "low"
        elif _soft_accept_text_for_artifact(answer_text, citations):
            logger.info(
                "R-5 soft-accepted text for %s (len=%d, cites=%d)",
                intent, len(answer_text), len(citations),
            )
            expected_output = "text"
            layer_used = "text_degraded"
            if confidence_band == "medium":
                confidence_band = "low"

    # When the templated fallback OR the soft-accept path fired, the
    # text response IS the agreed degradation path — skip the strict-
    # artifact contract guard.  The guard exists to catch *silent*
    # LLM downgrades, not deliberate observable ones.
    if (
        expected_output != "text"
        and artifact_obj is None
        and layer_used not in ("template", "text_degraded")
    ):
        # Normaliser + retry both failed → surface a precise reason
        # so ops dashboards / the frontend can distinguish this drift
        # case from the generic "Claude dropped payload" ones.
        if svg_unrecoverable:
            reason = "svg_malformed_unrecoverable"
        elif mermaid_unrecoverable:
            reason = "mermaid_malformed_unrecoverable"
        else:
            reason = _artifact_failure_reason(
                artifact_type=artifact_type,
                raw_artifact=raw_artifact,
            )
        logger.warning(
            "intent=%s expected %s but produced no artifact (reason=%s) "
            "— degrading to templated fallback",
            intent, expected_output, reason,
        )
        # Fix A — instead of emitting an ``error`` + ``done`` terminus
        # (which produces an empty "Answer not received" state in the
        # UI), degrade to the Layer-3 templated fallback.  The user
        # always gets SOMETHING back — retrieval bullets + an apology
        # — with ``confidence_band="low"``.  Ops still sees the
        # downgrade via the warning log and the ``agent_source``
        # column.
        from app.responder_templates import build_template
        tool_input = build_template(intent, question, hits)
        layer_used = "template"
        # Re-extract fields from the new tool_input.
        raw_answer = str(tool_input.get("answer_text", "")).strip()
        answer_text, _ = _strip_schema_leak(_decode_escapes(raw_answer))
        confidence_band = str(tool_input.get("confidence_band", "low")).strip().lower()
        safety_notes = [
            _strip_schema_leak(_decode_escapes(s))[0]
            for s in (tool_input.get("safety_notes") or [])
        ]
        artifact_type = "text"
        raw_artifact = None
        citations = []
        for c in tool_input.get("citations") or []:
            try:
                citations.append(Citation(
                    page=int(c.get("page", 0)),
                    section=_normalise_section(c.get("section")),
                    document_id=document_id,
                ))
            except Exception:
                continue
        artifact_obj = None

    # ── Safety overlay ──────────────────────────────────────────────────────
    # Setup + troubleshooting turns routinely gloss over hazards
    # buried in the same section.  The overlay extracts any
    # safety-tagged chunk the retriever already pulled and appends it
    # to ``safety_notes`` so the frontend surfaces a warning callout.
    # Pure text scan, no Claude call (~1 ms).  Flag-gated.
    if _cfg.SAFETY_OVERLAY_ENABLED and intent in ("setup", "troubleshooting"):
        extra = _overlay_safety(hits)
        if extra:
            # Preserve Claude's own safety_notes; append overlay-
            # extracted notes that aren't already represented.  An
            # overlay note is considered a duplicate when ANY
            # existing note starts with the same first 80 chars —
            # handles paraphrases where the overlay's short
            # extraction is a prefix of Claude's longer note.
            existing_prefixes = [
                s.strip()[:80] for s in safety_notes if isinstance(s, str)
            ]
            for note in extra:
                note_prefix = note.strip()[:80]
                if any(
                    note_prefix and (
                        ep.startswith(note_prefix) or note_prefix.startswith(ep)
                    )
                    for ep in existing_prefixes
                ):
                    continue
                safety_notes.append(note)
                existing_prefixes.append(note_prefix)

    response = Response(
        answer_text=answer_text,
        citations=citations,
        artifact_payload=artifact_obj,
        safety_notes=safety_notes,
        confidence_band=confidence_band,
        skill_used=result.skill_used,
        intent=intent,
    )
    result.response = response
    result.layer_used = layer_used

    # ── Emit answer event ────────────────────────────────────────────────────
    payload = {
        "answer_text":     answer_text,
        "confidence_band": confidence_band,
        "pages_cited":     sorted({c.page for c in citations}),
        "citations": [
            {"page": c.page, "section": c.section, "document_id": c.document_id}
            for c in citations
        ],
        "unresolved":   [],
        "has_artifact": artifact_obj is not None,
        "skill_used":   result.skill_used,
        "intent":       intent,
        "safety_notes": list(safety_notes),
    }
    if artifact_obj is not None:
        payload["artifact"] = artifact_obj
        result.events.append(_ev("artifact", **payload))
    else:
        result.events.append(_ev("token", **payload))

    # ── Context-aware suggestions ───────────────────────────────────────────
    # Build a structured :class:`SuggestionContext` so the skill can
    # emit intent-aware follow-ups.  Top section comes from the
    # highest-RRF hit so ``top_section`` reflects the answer's anchor.
    top_section = ""
    if hits:
        top_section = (hits[0].section_heading or "").strip()
    suggestion_ctx = SuggestionContext(
        question=question,
        answer_text=answer_text,
        intent=intent,
        artifact_type=artifact_type if artifact_obj is not None else "text",
        pages_cited=sorted({c.page for c in citations}),
        top_section=top_section,
    )
    suggestions = _suggest_next(suggestion_ctx)
    if suggestions:
        result.events.append(_ev("suggestions", items=suggestions))

    result.events.append(_ev("done", budget={}))
    return result


def load_history(session_id: str) -> list[dict[str, str]]:
    """Fetch the last 4 {question, answer} pairs for a session, oldest first."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT question, answer
            FROM session_queries
            WHERE session_id = %s AND status = 'answered'
            ORDER BY created_at DESC
            LIMIT 4
            """,
            (session_id,),
        ).fetchall()
    return [{"question": r["question"], "answer": r["answer"] or ""} for r in reversed(rows)]


__all__ = ["answer_turn", "load_history", "TurnResult"]
