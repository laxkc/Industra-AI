"""Clarification skill — asks 1–2 targeted questions when intent is
``unclear`` and returns them so the turn engine can short-circuit."""
from __future__ import annotations

from app import claude, skills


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
