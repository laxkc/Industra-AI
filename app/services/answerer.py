"""
Phase 9 — Claude Answering.

Takes a user question + a Context object (from Phase 8 context_builder) and
generates a grounded, structured answer using Claude claude-haiku-4-5 via the
Anthropic SDK.

Uses tool_use to enforce a strict output schema so downstream code can always
rely on typed fields rather than parsing free-form prose.

Pipeline
--------
  question + context.text
        ↓
  Claude claude-haiku-4-5 (tool_use)
        ↓
  Answer dataclass

Public API
----------
  answer_question(question: str, context: Context) → Answer
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import anthropic

from app.config import ANTHROPIC_API_KEY
from app.services.context_builder import Context

logger = logging.getLogger(__name__)

# ── Model config ──────────────────────────────────────────────────────────────

_MODEL = "claude-haiku-4-5"
_MAX_TOKENS = 1024

# ── System prompt ─────────────────────────────────────────────────────────────

_SYSTEM_PROMPT = """\
You are a precise technical assistant for the Vulcan OmniPro 220 multi-process welding machine.

Your job is to answer the user's question using ONLY the context extracted from the official \
Vulcan OmniPro 220 product manual that is provided below.

STRICT RULES:
1. Answer ONLY from the provided context. Never use outside knowledge or make assumptions.
2. If the context does not contain enough information, say exactly:
   "The manual does not contain sufficient information to answer this question."
3. Be specific and precise — include exact values, settings, steps, warnings, and part numbers \
from the context.
4. When the answer involves a diagram or figure, reference it explicitly (e.g. "See Figure 3-1 \
on page 12").
5. Cite every page number and section heading that directly supports your answer.
6. Never paraphrase safety warnings — quote them verbatim.
7. If the answer spans multiple steps, present them in the exact order given in the manual.
8. If a ``DATA_LAYER_HITS`` section appears at the top of the context, it contains authoritative \
numeric / polarity / troubleshooting / safety rows extracted directly from specific manual pages. \
Quote those values verbatim, cite the listed ``pages``, and never substitute different numbers.
"""

# ── Structured-output tool ────────────────────────────────────────────────────

_ANSWER_TOOL: dict = {
    "name": "submit_answer",
    "description": (
        "Submit the final structured answer. "
        "Call this exactly once after reasoning through the context."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "answer": {
                "type": "string",
                "description": (
                    "The complete, grounded answer to the user's question. "
                    "Use markdown for lists and emphasis where appropriate."
                ),
            },
            "pages_cited": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "Page numbers from the context that directly support this answer.",
            },
            "sections_cited": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Section headings from the context that support this answer.",
            },
            "has_diagrams": {
                "type": "boolean",
                "description": (
                    "True if the answer references or relies on figures/diagrams from the manual."
                ),
            },
            "confidence": {
                "type": "string",
                "enum": ["high", "medium", "low"],
                "description": (
                    "high — answer is clearly and fully supported by the context; "
                    "medium — answer is partially supported or context has gaps; "
                    "low — context is insufficient to give a reliable answer."
                ),
            },
        },
        "required": [
            "answer",
            "pages_cited",
            "sections_cited",
            "has_diagrams",
            "confidence",
        ],
    },
}


# ── Answer dataclass ──────────────────────────────────────────────────────────

@dataclass
class Answer:
    answer: str
    pages_cited: list[int] = field(default_factory=list)
    sections_cited: list[str] = field(default_factory=list)
    has_diagrams: bool = False
    confidence: str = "low"
    image_paths: list[str] = field(default_factory=list)  # from context (Phase 10)


# ── Fallback answer ───────────────────────────────────────────────────────────

_FALLBACK = Answer(
    answer=(
        "The manual does not contain sufficient information to answer this question."
    ),
    confidence="low",
)


# ── Core function ─────────────────────────────────────────────────────────────

def _build_user_message(question: str, context: Context) -> tuple[str, "DataLayerBlock | None"]:
    """
    Build the user-message string for Claude and optionally prepend a
    ``DATA_LAYER_HITS`` block when DATA_LAYER_ENABLED is set and the rule
    router matches the question.

    Returns (message, data_block).  The second element lets the caller
    merge ``pages_cited`` back into the final Answer.
    """
    from app import config as _cfg  # local import — avoids circular init

    data_block = None
    if _cfg.DATA_LAYER_ENABLED:
        try:
            from app.services.data_layer_router import route as _route
            data_block = _route(question)
        except Exception:  # pragma: no cover — defensive
            logger.exception("Data-layer router raised; continuing without it.")
            data_block = None

    header = f"CONTEXT FROM THE VULCAN OMNIPRO 220 MANUAL:\n{'─' * 60}\n"
    prelude = ""
    if data_block and data_block.rendered_text:
        prelude = (
            "DATA_LAYER_HITS (prefer these authoritative values over free-text context below):\n"
            f"{data_block.rendered_text}\n"
            f"{'─' * 60}\n"
        )
    user_message = (
        f"{prelude}"
        f"{header}"
        f"{context.text}\n"
        f"{'─' * 60}\n\n"
        f"QUESTION: {question}"
    )
    return user_message, data_block


def answer_question(question: str, context: Context) -> Answer:
    """
    Send the question + context to Claude and return a structured Answer.

    When ``config.DATA_LAYER_ENABLED`` is True, the deterministic data-layer
    router runs first and prepends a ``DATA_LAYER_HITS`` block to the
    Claude prompt.  The answerer's system prompt instructs Claude to quote
    those values verbatim instead of inventing alternatives.

    If the context is empty or the API call fails, a low-confidence fallback
    answer is returned rather than raising an exception — the endpoint should
    always return a response.
    """
    if not context.text or context.text == "(No relevant context found.)":
        logger.warning("answer_question: no context available for question: %r", question)
        return _FALLBACK

    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    user_message, data_block = _build_user_message(question, context)

    # Retry up to 3 times with exponential backoff for rate-limit errors
    import time

    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            response = client.messages.create(
                model=_MODEL,
                max_tokens=_MAX_TOKENS,
                system=_SYSTEM_PROMPT,
                tools=[_ANSWER_TOOL],
                tool_choice={"type": "any"},   # force tool use
                messages=[{"role": "user", "content": user_message}],
            )
            break   # success — exit retry loop
        except anthropic.RateLimitError as exc:
            wait = 2 ** (attempt + 1)  # 2s, 4s, 8s
            logger.warning(
                "Claude rate limit on attempt %d — retrying in %ds: %s",
                attempt + 1, wait, exc,
            )
            time.sleep(wait)
            last_exc = exc
        except anthropic.APIError as exc:
            logger.error("Claude API error in answer_question: %s", exc)
            return _FALLBACK
    else:
        logger.error("Claude rate limit persisted after 3 retries: %s", last_exc)
        return _FALLBACK

    # Extract the tool_use block
    tool_input: dict | None = None
    for block in response.content:
        if block.type == "tool_use" and block.name == "submit_answer":
            tool_input = block.input
            break

    if not tool_input:
        logger.warning("Claude did not call submit_answer — falling back.")
        # Try to use any text block as a plain answer
        for block in response.content:
            if hasattr(block, "text") and block.text:
                return Answer(
                    answer=block.text,
                    pages_cited=context.pages_referenced,
                    sections_cited=context.section_headings,
                    confidence="low",
                    image_paths=context.image_paths if context.image_paths else [],
                )
        return _FALLBACK

    pages_cited = list(tool_input.get("pages_cited", []))
    sections_cited = list(tool_input.get("sections_cited", []))

    # Merge deterministic-data pages/sections so Answer.pages_cited is a union of
    # Claude's own citations and the authoritative rows fed in via the pre-step.
    if data_block and data_block.has_hits():
        for r in data_block.tool_results:
            if not r.is_hit() or not r.provenance:
                continue
            for p in r.provenance.source_pages:
                if p not in pages_cited:
                    pages_cited.append(p)
            for s in r.provenance.source_sections:
                if s not in sections_cited:
                    sections_cited.append(s)

    return Answer(
        answer=tool_input.get("answer", _FALLBACK.answer),
        pages_cited=pages_cited,
        sections_cited=sections_cited,
        has_diagrams=tool_input.get("has_diagrams", False),
        confidence=tool_input.get("confidence", "low"),
        image_paths=context.image_paths if context.image_paths else [],
    )
