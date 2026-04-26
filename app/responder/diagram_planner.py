"""Optional pre-pass that emits a structured diagram plan
(views / components / layout) consumed by ``generate_diagram.md``.
Flag-gated by ``DIAGRAM_PLANNER_ENABLED``."""
from __future__ import annotations

import logging

from app import claude, skills


logger = logging.getLogger(__name__)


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
