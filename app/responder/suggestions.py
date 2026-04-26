"""Follow-up suggestion generation — runs after the answer event so the
UI can render 2–3 prompt chips."""
from __future__ import annotations

from dataclasses import dataclass, field

from app import claude, skills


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
