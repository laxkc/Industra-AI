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
