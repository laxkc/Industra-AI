"""User-message + memory-system-prompt builders for the responder turn."""
from __future__ import annotations

from .diagram_planner import _render_diagram_plan


def _build_user_message(
    question: str,
    history: list[dict[str, str]] | None,
    evidence_block: str,
    intent: str,
    diagram_plan: dict | None,
) -> str:
    """Assemble the user prompt: ``PRIOR_TURNS`` + ``EVIDENCE`` + ``QUESTION``,
    plus an optional ``PLAN`` block when the diagram planner ran."""
    parts: list[str] = []
    if history:
        parts.append("PRIOR_TURNS:")
        for h in history[-4:]:
            parts.append(f"Q: {h.get('question', '')}")
            parts.append(f"A: {h.get('answer', '')}")
        parts.append("")
    parts.append("EVIDENCE:")
    parts.append(evidence_block or "(no relevant passages retrieved)")
    parts.append("")
    parts.append(f"QUESTION: {question}")
    if diagram_plan and intent == "diagram":
        parts.append("")
        parts.append("PLAN:")
        parts.append(_render_diagram_plan(diagram_plan))
    return "\n".join(parts)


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
