"""
Phase 10 — Artifact Generator.

Generates rich, interactive artifacts from a question + context using Claude.
Each generator produces a specific format tailored to the output type:

  diagram       → Mermaid graph LR string
  flowchart     → Mermaid flowchart TD string
  calculator    → React component JSX string (rendered in sandboxed iframe)
  configurator  → React component JSX string (process+material+thickness → settings)
  card          → JSON dict (title + rows list) rendered as a spec table

All generators:
  - Return an Artifact dataclass on success
  - Return a fallback text Artifact on any failure (never raises)
  - Use claude-haiku-4-5 with strict prompts and tool_use for structured output

Public API
----------
  generate_artifact(output_type, question, context, answer) → Artifact
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import anthropic

from app.config import ANTHROPIC_API_KEY
from app.services.context_builder import Context

logger = logging.getLogger(__name__)

_MODEL = "claude-haiku-4-5"
_MAX_TOKENS = 2048


# ── Artifact dataclass ────────────────────────────────────────────────────────

@dataclass
class Artifact:
    artifact_type: str    # diagram | flowchart | calculator | configurator | card | text
    content: str          # Mermaid string | React JSX string | JSON string | plain text
    title: str            # display label shown above the artifact


_FALLBACK_ARTIFACT = Artifact(artifact_type="text", content="", title="")


# ── Shared Claude helper ──────────────────────────────────────────────────────

def _call_claude(tool_name: str, tool_schema: dict, user_prompt: str) -> dict | None:
    """
    Call Claude with a single tool and return the tool_use input dict.
    Returns None on any failure.
    """
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    try:
        response = client.messages.create(
            model=_MODEL,
            max_tokens=_MAX_TOKENS,
            tools=[tool_schema],
            tool_choice={"type": "any"},
            messages=[{"role": "user", "content": user_prompt}],
        )
        for block in response.content:
            if block.type == "tool_use" and block.name == tool_name:
                return block.input
    except anthropic.RateLimitError as exc:
        logger.warning("Artifact generator rate limited: %s", exc)
    except anthropic.APIError as exc:
        logger.error("Artifact generator API error: %s", exc)
    return None


# ── 1. Diagram generator ──────────────────────────────────────────────────────

_DIAGRAM_TOOL = {
    "name": "submit_diagram",
    "description": "Submit a Mermaid graph LR diagram.",
    "input_schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Short title for the diagram (5-8 words)"},
            "mermaid": {
                "type": "string",
                "description": (
                    "Valid Mermaid graph LR syntax. "
                    "Use only nodes and arrows. Max 12 nodes. "
                    "Node labels must be short (1-4 words). "
                    "Do NOT include ```mermaid fences — raw syntax only."
                ),
            },
        },
        "required": ["title", "mermaid"],
    },
}


def generate_diagram(question: str, context: Context, answer: str) -> Artifact:
    prompt = (
        f"MANUAL CONTEXT:\n{context.text[:3000]}\n\n"
        f"QUESTION: {question}\n"
        f"ANSWER SUMMARY: {answer[:300]}\n\n"
        "Create a Mermaid graph LR diagram that visually shows the connections, "
        "wiring, or physical setup described in the answer. "
        "Use the exact component names from the manual. "
        "Keep it simple — max 12 nodes, short labels."
    )
    result = _call_claude("submit_diagram", _DIAGRAM_TOOL, prompt)
    if not result:
        return _FALLBACK_ARTIFACT
    return Artifact(
        artifact_type="diagram",
        content=result.get("mermaid", ""),
        title=result.get("title", "Connection Diagram"),
    )


# ── 2. Flowchart generator ────────────────────────────────────────────────────

_FLOWCHART_TOOL = {
    "name": "submit_flowchart",
    "description": "Submit a Mermaid flowchart TD decision tree for troubleshooting.",
    "input_schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Short title (5-8 words)"},
            "mermaid": {
                "type": "string",
                "description": (
                    "Valid Mermaid flowchart TD syntax. "
                    "Use diamond shapes for yes/no decisions: {Decision?}. "
                    "Use rectangles for actions: [Action]. "
                    "Max 8 decision nodes. Label edges with Yes/No. "
                    "End nodes should be rectangular with the resolution. "
                    "Do NOT include ```mermaid fences — raw syntax only."
                ),
            },
        },
        "required": ["title", "mermaid"],
    },
}


def generate_flowchart(question: str, context: Context, answer: str) -> Artifact:
    prompt = (
        f"MANUAL CONTEXT:\n{context.text[:3000]}\n\n"
        f"QUESTION: {question}\n"
        f"ANSWER SUMMARY: {answer[:300]}\n\n"
        "Create a Mermaid flowchart TD troubleshooting decision tree based on the "
        "manual's guidance. Start from the symptom, branch on yes/no checks, "
        "end at specific solutions. Max 8 decision nodes."
    )
    result = _call_claude("submit_flowchart", _FLOWCHART_TOOL, prompt)
    if not result:
        return _FALLBACK_ARTIFACT
    return Artifact(
        artifact_type="flowchart",
        content=result.get("mermaid", ""),
        title=result.get("title", "Troubleshooting Guide"),
    )


# ── 3. Calculator generator ───────────────────────────────────────────────────

_CALCULATOR_TOOL = {
    "name": "submit_calculator",
    "description": "Submit a self-contained React calculator component.",
    "input_schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Short title (4-6 words)"},
            "jsx": {
                "type": "string",
                "description": (
                    "A complete, self-contained React component as a string. "
                    "Must use only React hooks (useState). No imports needed — "
                    "React is available globally. "
                    "Export default a functional component named Calculator. "
                    "Use inline styles only (no Tailwind, no CSS classes). "
                    "Include sliders or number inputs for user inputs. "
                    "Show the computed result prominently. "
                    "Base all values on the manual context provided."
                ),
            },
        },
        "required": ["title", "jsx"],
    },
}


def generate_calculator(question: str, context: Context, answer: str) -> Artifact:
    prompt = (
        f"MANUAL CONTEXT:\n{context.text[:3000]}\n\n"
        f"QUESTION: {question}\n"
        f"ANSWER SUMMARY: {answer[:300]}\n\n"
        "Create a React calculator component that lets the user interact with the "
        "numerical information from the manual (e.g. adjust amperage → see duty cycle, "
        "or select voltage → see current range). "
        "Base all values and formulas strictly on the manual context. "
        "Component must be self-contained with inline styles."
    )
    result = _call_claude("submit_calculator", _CALCULATOR_TOOL, prompt)
    if not result:
        return _FALLBACK_ARTIFACT
    return Artifact(
        artifact_type="calculator",
        content=result.get("jsx", ""),
        title=result.get("title", "Interactive Calculator"),
    )


# ── 4. Card generator ─────────────────────────────────────────────────────────

_CARD_TOOL = {
    "name": "submit_card",
    "description": "Submit a structured spec/comparison card as JSON.",
    "input_schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Card heading (4-7 words)"},
            "headers": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Column headers for the table (2-4 columns)",
            },
            "rows": {
                "type": "array",
                "items": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "description": "Table rows — each row is a list of cell values matching headers",
            },
            "note": {
                "type": "string",
                "description": "Optional footnote or safety note (1 sentence max)",
            },
        },
        "required": ["title", "headers", "rows"],
    },
}


def generate_card(question: str, context: Context, answer: str) -> Artifact:
    import json

    prompt = (
        f"MANUAL CONTEXT:\n{context.text[:3000]}\n\n"
        f"QUESTION: {question}\n"
        f"ANSWER SUMMARY: {answer[:300]}\n\n"
        "Create a structured spec card table from the manual's information. "
        "Extract the key specifications, comparisons, or list items into clean "
        "table rows. Use exact values from the manual."
    )
    result = _call_claude("submit_card", _CARD_TOOL, prompt)
    if not result:
        return _FALLBACK_ARTIFACT
    return Artifact(
        artifact_type="card",
        content=json.dumps(result),
        title=result.get("title", "Specifications"),
    )


# ── 5. Configurator generator ─────────────────────────────────────────────────

_CONFIGURATOR_TOOL = {
    "name": "submit_configurator",
    "description": "Submit a self-contained React configurator component.",
    "input_schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Short title (4-6 words)"},
            "jsx": {
                "type": "string",
                "description": (
                    "A complete, self-contained React component as a string. "
                    "Must use only React hooks (useState). No imports needed — "
                    "React is available globally. "
                    "Export default a functional component named Configurator. "
                    "Provide dropdowns or radio buttons for process (MIG/TIG/Stick/Flux-Core), "
                    "material type, and material thickness. "
                    "On selection, display the full recommended settings panel: "
                    "voltage, wire speed, amperage, polarity, gas, wire diameter — "
                    "all sourced from the manual context. "
                    "Use inline styles only. Show a 'Not specified in manual' label "
                    "for any combination not covered by the context."
                ),
            },
        },
        "required": ["title", "jsx"],
    },
}


def generate_configurator(question: str, context: Context, answer: str) -> Artifact:
    prompt = (
        f"MANUAL CONTEXT:\n{context.text[:4000]}\n\n"
        f"QUESTION: {question}\n"
        f"ANSWER SUMMARY: {answer[:300]}\n\n"
        "Create a React configurator component that lets the user select welding process, "
        "material, and thickness, then shows the recommended settings from the manual. "
        "Hard-code the settings data from the manual context directly into the component. "
        "Show 'Not specified in manual' for any combination not in the context. "
        "Self-contained, inline styles only."
    )
    result = _call_claude("submit_configurator", _CONFIGURATOR_TOOL, prompt)
    if not result:
        return _FALLBACK_ARTIFACT
    return Artifact(
        artifact_type="configurator",
        content=result.get("jsx", ""),
        title=result.get("title", "Welding Settings Configurator"),
    )


# ── Public dispatcher ─────────────────────────────────────────────────────────

_GENERATORS = {
    "diagram": generate_diagram,
    "flowchart": generate_flowchart,
    "calculator": generate_calculator,
    "card": generate_card,
    "configurator": generate_configurator,
}


def generate_artifact(
    output_type: str,
    question: str,
    context: Context,
    answer: str = "",
) -> Artifact:
    """
    Generate the appropriate artifact for the given output type.

    Always returns an Artifact — falls back to a text artifact on any failure
    so the answer response is never blocked.
    """
    if output_type == "text":
        return Artifact(artifact_type="text", content="", title="")

    generator = _GENERATORS.get(output_type)
    if not generator:
        return _FALLBACK_ARTIFACT

    try:
        artifact = generator(question, context, answer)
        # Validate content is non-empty
        if not artifact.content.strip():
            logger.warning("Artifact generator returned empty content for type=%s", output_type)
            return _FALLBACK_ARTIFACT
        return artifact
    except Exception as exc:
        logger.error("Artifact generation failed for type=%s: %s", output_type, exc)
        return _FALLBACK_ARTIFACT
