"""Anthropic ``tool_use`` schemas for the responder turn.

Two variants:

- ``_RESPONDER_TOOL`` is the general schema accepting any artifact_type
  (text, calculator, configurator, card, table, flowchart, diagram_*).
- ``_DIAGRAM_RESPONDER_TOOL`` locks ``artifact_type`` to ``diagram_spatial``
  and makes ``artifact_payload`` required, forcing Claude into the SVG
  contract on diagram intent.
"""
from __future__ import annotations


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
                         "calculator", "configurator", "card", "table", "stepper"],
                "description": (
                    "Which output shape your answer uses. The skill-specific "
                    "system prompt selects the correct shape — follow it. "
                    "'stepper' for setup / operating procedures with 3+ ordered "
                    "steps; 'card' / 'table' / 'calculator' / 'configurator' "
                    "for structured numeric or selectable data; 'flowchart' / "
                    "'diagram_*' for visualisations; 'text' only when none of "
                    "the structured shapes fit (rare)."
                ),
            },
            "artifact_payload": {
                "type": ["object", "null"],
                "description": (
                    "Null for plain text answers. For flowchart / diagram_* : "
                    "{content: '<mermaid or svg source>'}. "
                    "For calculator / configurator / card / table : the typed dict "
                    "documented in docs/api.md §6.6. "
                    "For stepper: {title: str, steps: list[{n: int, text: str, "
                    "page: int, section: str}]} — one entry per ordered step, "
                    "verbatim from the manual, with the page number that "
                    "documents this exact step."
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

# Setup-specific variant.  Locks ``artifact_type`` to ``["stepper"]`` and
# makes ``artifact_payload`` required so Claude can't default back to
# emitting numbered markdown in ``answer_text``.  Mirrors the
# ``_DIAGRAM_RESPONDER_TOOL`` pattern that enforces SVG for diagram intent.
#
# Background: with the general ``_RESPONDER_TOOL`` schema, only ~40% of
# setup-intent turns actually emitted a stepper artifact in
# behavioural testing — Claude's training-distribution prior for "how
# do I do X" is markdown numbered lists, and the skill-prompt
# directive "MUST emit stepper" was insufficient to override it.
# Schema-level lockdown removes the escape.
_STEPPER_RESPONDER_TOOL: dict = {
    "name": "submit_response",
    "description": (
        "Submit the procedural response. Call this exactly once after reading "
        "the evidence. You MUST produce a stepper artifact (artifact_type='stepper' "
        "with a typed payload) — never plain text. The frontend renders prev/next "
        "navigation, mark-done tickbox, and an inline page-image preview per step. "
        "Grounding rules: every step's `text` is verbatim from the evidence; "
        "every `page` is the page where THAT step appears."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "answer_text": {
                "type": "string",
                "description": (
                    "ONE sentence introducing the procedure. The actual steps "
                    "live in artifact_payload.steps[] — do not duplicate them "
                    "in answer_text."
                ),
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
                "enum": ["stepper"],
                "description": "Always 'stepper' for this tool.",
            },
            "artifact_payload": {
                "type": "object",
                "description": (
                    "Required. Shape: {title: str, steps: list[{n:int, text:str, "
                    "page:int, section:str}]}. `text` is verbatim from the manual; "
                    "`page` is the page where that step appears (different steps "
                    "may sit on different pages); `n` is the displayed step "
                    "number (1-indexed, or the manual's printed number)."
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
