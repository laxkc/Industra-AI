"""User-message + memory-system-prompt builders for the responder turn.

Two output shapes for the user message:

  - ``build_user_message_str`` (legacy) returns one concatenated string;
    used when prompt caching is OFF.
  - ``build_user_message_blocks`` (new) returns a list of Anthropic
    content blocks: EVIDENCE first (marked cacheable), then PRIOR_TURNS,
    then QUESTION.  EVIDENCE-first ordering maximises cache prefix hits
    across retries + memory-loop iterations within a single turn (the
    EVIDENCE bytes are constant; PRIOR_TURNS + QUESTION change per turn
    but don't sit at the front of the cache prefix).

The legacy underscore-prefixed name ``_build_user_message`` stays as the
default; it dispatches to either shape based on ``PROMPT_CACHE_ENABLED``
so callers don't have to branch.
"""
from __future__ import annotations

from app import config as _cfg

from .diagram_planner import _render_diagram_plan


def _evidence_text(
    question: str,
    evidence_block: str,
    intent: str,
    diagram_plan: dict | None,
) -> str:
    """The EVIDENCE block — the cacheable, turn-stable portion of the
    user prompt.  Includes the rendered diagram plan when present so it
    travels with the evidence (also stable within the turn)."""
    parts: list[str] = ["EVIDENCE:", evidence_block or "(no relevant passages retrieved)"]
    if diagram_plan and intent == "diagram":
        parts.append("")
        parts.append("PLAN:")
        parts.append(_render_diagram_plan(diagram_plan))
    return "\n".join(parts)


def _history_text(history: list[dict[str, str]] | None) -> str:
    """The PRIOR_TURNS block — volatile per turn, kept uncached, placed
    AFTER the cached evidence.

    Phase G packing rules:
      - Cap at HISTORY_KEEP_QUESTIONS_ONLY total turns
      - Most-recent HISTORY_KEEP_RECENT_FULL turns keep full Q+A
        (capped at HISTORY_ANSWER_MAX_CHARS per answer)
      - Older turns keep only the Q (answer body dropped — usually
        1-2K tokens of cited prose, the biggest history cost)
    """
    if not history:
        return ""
    cap_total = int(_cfg.HISTORY_KEEP_QUESTIONS_ONLY)
    keep_full = int(_cfg.HISTORY_KEEP_RECENT_FULL)
    answer_max = int(_cfg.HISTORY_ANSWER_MAX_CHARS)

    capped = history[-cap_total:]
    parts: list[str] = ["PRIOR_TURNS:"]
    cutover_index = len(capped) - keep_full
    for i, h in enumerate(capped):
        q = h.get("question", "")
        a = h.get("answer", "") or ""
        parts.append(f"Q: {q}")
        if i >= cutover_index:
            if len(a) > answer_max:
                a = a[: answer_max - 1].rstrip() + "…"
            parts.append(f"A: {a}")
        else:
            parts.append("A: <previous answer>")
    return "\n".join(parts)


def _question_text(question: str) -> str:
    return f"QUESTION: {question}"


def build_user_message_str(
    question: str,
    history: list[dict[str, str]] | None,
    evidence_block: str,
    intent: str,
    diagram_plan: dict | None,
) -> str:
    """Legacy single-string shape.  Order preserved for back-compat with
    test fakes that assert against the historical layout: PRIOR_TURNS
    first, then EVIDENCE, then QUESTION."""
    parts: list[str] = []
    if history:
        parts.append(_history_text(history))
        parts.append("")
    parts.append("EVIDENCE:")
    parts.append(evidence_block or "(no relevant passages retrieved)")
    parts.append("")
    parts.append(_question_text(question))
    if diagram_plan and intent == "diagram":
        parts.append("")
        parts.append("PLAN:")
        parts.append(_render_diagram_plan(diagram_plan))
    return "\n".join(parts)


def build_user_message_blocks(
    question: str,
    history: list[dict[str, str]] | None,
    evidence_block: str,
    intent: str,
    diagram_plan: dict | None,
) -> list[dict]:
    """Cacheable shape — three content blocks, EVIDENCE first + marked
    ephemeral so the system+tools+EVIDENCE prefix is identical across
    retries and memory-loop iterations within the 5-minute cache window.

    Block order:
      1. EVIDENCE (cached) — constant within turn
      2. PRIOR_TURNS (uncached) — omitted when no history
      3. QUESTION (uncached) — always last, the volatile suffix

    The diagram PLAN block (when present) rides inside EVIDENCE because
    it's also turn-stable and its inclusion shouldn't break the cache."""
    blocks: list[dict] = [{
        "type":          "text",
        "text":          _evidence_text(question, evidence_block, intent, diagram_plan),
        "cache_control": {"type": "ephemeral"},
    }]
    history_text = _history_text(history)
    if history_text:
        blocks.append({"type": "text", "text": history_text})
    blocks.append({"type": "text", "text": _question_text(question)})
    return blocks


def _build_user_message(
    question: str,
    history: list[dict[str, str]] | None,
    evidence_block: str,
    intent: str,
    diagram_plan: dict | None,
) -> str | list[dict]:
    """Dispatch to blocks shape when caching is enabled, string shape
    otherwise.  Returning a union keeps the call site (``turn.py``)
    free of a branch + lets the Claude client wrapper accept either
    shape uniformly."""
    if _cfg.PROMPT_CACHE_ENABLED:
        return build_user_message_blocks(
            question, history, evidence_block, intent, diagram_plan,
        )
    return build_user_message_str(
        question, history, evidence_block, intent, diagram_plan,
    )


def _build_memory_system_prompt(base_prompt: str) -> str:
    """Append the explicit memory-tool guidance to the skill's system prompt.

    Caps memory ops per turn, refuses silent overwrites on conflict, and
    keeps the per-session store to a single small file."""
    return base_prompt + (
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
