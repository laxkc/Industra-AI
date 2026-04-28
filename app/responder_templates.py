"""Layer-3 honest fallback templates.

When the responder's primary call (Layer 1, with memory tool) AND the
no-memory retry (Layer 2) both fail to return a usable Claude response,
the responder synthesises an answer from this module.  No Claude call.
Pure string formatting + retrieval-evidence formatting.

The user always gets *something* — a confidence-low response with the
top retrieval hits + an honest "the model didn't respond, please retry"
note.  The principle is: never return silence.

Each template returns a ``Response``-shaped dict with:
  - ``answer_text``: the user-facing text
  - ``artifact_type``: ``"text"``
  - ``artifact_payload``: ``None``
  - ``citations``: built from the retrieval hits
  - ``confidence_band``: ``"low"`` (always — this is a degraded path)
  - ``safety_notes``: ``[]``

Callers wrap this dict the same way they would a Claude response so
the rest of the responder pipeline (contract guard, normalisers,
suggest_next call, etc.) can flow over it without special-casing.
"""

from __future__ import annotations

from typing import Any

from app.retrieval import RetrievalResult


def build_template(
    intent: str,
    question: str,
    hits: list[RetrievalResult],
) -> dict[str, Any]:
    """Pick the right template for the intent and return a Claude-shaped
    response dict.  Always returns SOMETHING — never None."""
    if intent in ("diagram", "flowchart", "calculator", "configurator"):
        return _artifact_unavailable(intent, question, hits)
    if intent == "safety":
        return _safety_unavailable(question, hits)
    return _question_unavailable(question, hits)


def _question_unavailable(
    question: str,
    hits: list[RetrievalResult],
) -> dict[str, Any]:
    """Generic fallback for any text-intent turn.  Apologises that the
    model didn't respond + lists the top 2 retrieval hits as bullets so
    the user has something to work with."""
    bullets = _format_top_hits(hits, n=2)
    citations = _citations_from_hits(hits[:2])

    # Phase 4A — drop the "language model returned an unexpected response"
    # phrasing.  This template is deterministic Python; calling out the
    # LLM as the failure mode is misleading (the user is currently
    # *reading* the template, not the LLM's response).  Lead with what
    # the system can offer — the retrieval bullets — so the user has
    # actionable signal instead of an apology.
    body_parts = [
        "I couldn't fully process this question right now."
    ]
    if bullets:
        body_parts.append("")
        body_parts.append(
            "Here's what I retrieved from the manual that might be relevant:"
        )
        body_parts.append("")
        body_parts.append(bullets)
    body_parts.append("")
    body_parts.append("Try rephrasing, or click Retry.")

    return {
        "answer_text":      "\n".join(body_parts),
        "artifact_type":    "text",
        "artifact_payload": None,
        "citations":        citations,
        "confidence_band":  "low",
        "safety_notes":     [],
    }


def _safety_unavailable(
    question: str,
    hits: list[RetrievalResult],
) -> dict[str, Any]:
    """Safety questions get an extra "consult the manual directly" nudge
    because we can't take chances on degraded answers in this domain."""
    bullets = _format_top_hits(hits, n=2)
    citations = _citations_from_hits(hits[:2])

    # Phase 4A — same "no LLM blame" rewrite as the question template.
    # Safety-domain copy keeps the "consult the manual + support phone"
    # nudge regardless of why the synthesis path didn't fire.
    body_parts = [
        "I couldn't fully process this safety-related question right now.",
        "",
        "**Please consult the manual directly** before proceeding with any "
        "task that has safety implications.  When in doubt, contact "
        "support at 1-800-444-3353.",
    ]
    if bullets:
        body_parts.append("")
        body_parts.append("Pages from the manual that may apply:")
        body_parts.append("")
        body_parts.append(bullets)
    body_parts.append("")
    body_parts.append("Try rephrasing the question, or click Retry.")

    return {
        "answer_text":      "\n".join(body_parts),
        "artifact_type":    "text",
        "artifact_payload": None,
        "citations":        citations,
        "confidence_band":  "low",
        "safety_notes":     [],
    }


_ARTIFACT_NAMES: dict[str, str] = {
    "diagram":       "diagram",
    "flowchart":     "flowchart",
    "calculator":    "calculator",
    "configurator":  "settings configurator",
}


def _artifact_unavailable(
    intent: str,
    question: str,
    hits: list[RetrievalResult],
) -> dict[str, Any]:
    """For artifact intents the template can't synthesise the artifact
    itself (SVG / Mermaid / interactive config can't come from a
    template), but it CAN surface what retrieval actually found in the
    manual — so the user sees "I couldn't build X, but here's what the
    manual covers" instead of a content-free "click retry" message."""
    name = _ARTIFACT_NAMES.get(intent, intent)
    bullets = _format_top_hits(hits, n=2)
    citations = _citations_from_hits(hits[:2])

    body_parts = [
        f"I couldn't build a {name} for this question — the manual "
        f"doesn't contain the structured data a {name} needs."
    ]
    if bullets:
        body_parts.append("")
        body_parts.append(
            "Here's what I did find in the manual that may help:"
        )
        body_parts.append("")
        body_parts.append(bullets)
    body_parts.append("")
    body_parts.append(
        "Ask the underlying question as plain text, rephrase, or click "
        "Retry."
    )
    return {
        "answer_text":      "\n".join(body_parts),
        "artifact_type":    "text",
        "artifact_payload": None,
        "citations":        citations,
        "confidence_band":  "low",
        "safety_notes":     [],
    }


def _format_top_hits(hits: list[RetrievalResult], *, n: int) -> str:
    """Format the top ``n`` retrieval hits as a bullet list with page +
    section + a snippet of the chunk text.  Returns ``""`` when there
    are no hits — caller skips the section."""
    if not hits:
        return ""
    lines: list[str] = []
    for hit in hits[:n]:
        snippet = (hit.text or "").strip().replace("\n", " ")
        if len(snippet) > 200:
            snippet = snippet[:197].rstrip() + "..."
        section = hit.section_heading or "(no section)"
        lines.append(
            f"- **Page {hit.page_number} · {section}**: {snippet}"
        )
    return "\n".join(lines)


def _citations_from_hits(hits: list[RetrievalResult]) -> list[dict]:
    """Build citation dicts from retrieval hits.  Matches the
    Claude-tool-input shape (``{page, section}``) so the responder's
    normal citation-extraction loop accepts them unchanged."""
    out: list[dict] = []
    for h in hits:
        out.append({
            "page":    h.page_number,
            "section": h.section_heading or "",
        })
    return out


__all__ = ["build_template"]
