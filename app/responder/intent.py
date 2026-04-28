"""Intent detection (single-pick + ranked v2) and the dispatch maps the
turn engine routes on.

``_INTENT_TO_SKILL`` maps a detected intent to its skill markdown file;
``_INTENT_TO_OUTPUT_TYPE`` maps it to the artifact-type the strict
contract guard enforces.  ``_evidence_reroute_intent`` (Phase C) downgrades
artifact intents to ``question`` when retrieval lacks the chunk types the
artifact skill needs.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from app import claude, config as _cfg, skills


logger = logging.getLogger(__name__)


_INTENT_TO_SKILL: dict[str, str] = {
    "setup":           "generate_steps.md",
    "troubleshooting": "troubleshoot_issue.md",
    "question":        "generate_answer.md",
    "diagram":         "generate_diagram.md",
    "safety":          "safety_answer.md",
    "calculator":      "generate_calculator.md",
    "configurator":    "generate_configurator.md",
    "flowchart":       "generate_flowchart.md",
}

_INTENT_TO_OUTPUT_TYPE: dict[str, str] = {
    "setup":           "stepper",
    "troubleshooting": "text",
    "question":        "text",
    "diagram":         "diagram_spatial",
    "safety":          "text",
    "calculator":      "calculator",
    "configurator":    "configurator",
    "flowchart":       "flowchart",
}

_VALID_INTENTS = frozenset(_INTENT_TO_SKILL) | {"unclear"}


# Phase C — chunk types each artifact skill needs to produce a valid
# artifact.  If retrieval returns NONE of these types for an artifact
# intent, the turn reroutes to the ``question`` intent to avoid a
# guaranteed R-5 failure + template fallback.  Non-artifact intents
# are not checked here.
#
# ``calculator`` accepts ``text`` too (in addition to table/table_spec)
# because data the calculator needs (duty cycle pairs, wire-feed/voltage
# tables) often lives in prose paragraphs rather than as a structured
# tables[] entry from the page structurer.  The calculator skill's own
# hard-grounding-guard then decides whether the retrieved evidence is
# rich enough to actually emit a calculator artifact (vs falling back
# to text with the documented values quoted).  Pre-fix this map gated
# the skill out before it saw the evidence — for documents where the
# structurer didn't extract any tables[] entries, every calculator
# question rerouted to ``question``, the user got text instead of the
# requested widget.
_ARTIFACT_INTENT_REQUIRED_CHUNK_TYPES: dict[str, frozenset[str]] = {
    "configurator": frozenset({
        "table", "table_spec",
    }),
    "calculator": frozenset({
        "table", "table_spec", "text",
    }),
    "flowchart": frozenset({
        "steps", "table_troubleshooting",
    }),
    # Diagram requires a figure or a wiring/polarity table for grounding.
    # Without a figure on the target page, Claude can only draw from
    # prose — low success rate.
    "diagram": frozenset({
        "figure", "table",
    }),
}


def _evidence_reroute_intent(
    intent: str,
    hits: "list",
) -> tuple[str, str | None]:
    """Phase C — if the original intent is an artifact intent but the
    top-K retrieval doesn't contain ANY of the chunk types that skill
    needs, reroute to ``question`` and return a reason string for
    observability.  Returns ``(final_intent, reroute_reason)`` where
    ``reroute_reason`` is ``None`` if no reroute happened.

    Scope: only artifact intents (configurator / calculator / diagram
    / flowchart).  Text intents pass through unchanged."""
    required = _ARTIFACT_INTENT_REQUIRED_CHUNK_TYPES.get(intent)
    if not required:
        return intent, None
    chunk_types_present = {h.chunk_type for h in hits[:10]}
    if chunk_types_present & required:
        return intent, None
    reason = f"no_{'_or_'.join(sorted(required))}_chunks"
    return "question", reason


_INTENT_TOOL: dict = {
    "name": "classify_intent",
    "description": "Classify the user question into exactly one intent.",
    "input_schema": {
        "type": "object",
        "properties": {
            "intent": {
                "type": "string",
                "enum": [
                    "setup", "troubleshooting", "question",
                    "diagram", "safety",
                    "calculator", "configurator", "flowchart",
                    "unclear",
                ],
            },
        },
        "required": ["intent"],
    },
}

# Ranked-list intent variant.  Claude returns every intent it considered
# with a confidence; the dispatcher applies tie-break rules.  The
# legacy single-pick path uses ``_INTENT_TOOL`` above.
_INTENT_TOOL_V2: dict = {
    "name": "classify_intent",
    "description": (
        "Classify the user question into a ranked list of intents. "
        "``intents`` is the full enumeration the model considered, "
        "sorted primary-first by confidence.  ``primary_reason`` is "
        "a one-sentence explanation used only for telemetry."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "intents": {
                "type": "array",
                "minItems": 1,
                "maxItems": 6,
                "items": {
                    "type": "object",
                    "properties": {
                        "label": {
                            "type": "string",
                            "enum": [
                                "setup", "troubleshooting", "question",
                                "diagram", "safety",
                                "calculator", "configurator", "flowchart",
                                "unclear",
                            ],
                        },
                        "confidence": {
                            "type": "number",
                            "minimum": 0.0,
                            "maximum": 1.0,
                        },
                    },
                    "required": ["label", "confidence"],
                },
            },
            "primary_reason": {"type": "string"},
        },
        "required": ["intents"],
    },
}


@dataclass
class IntentDecision:
    """Intent-detector output.

    ``primary`` is the chosen intent (post tie-break).  ``ranking``
    is every intent Claude considered, sorted primary-first; the
    dispatcher inspects positions 1–2 to decide whether to override
    the primary.  ``confidence`` is the primary's confidence before
    any tie-break; ``tiebroken`` is True when the dispatcher moved
    a diagram candidate ahead of the model's first pick.

    ``reason`` is an opaque string the model emitted for telemetry;
    the dispatcher never branches on it."""
    primary: str
    ranking: list[tuple[str, float]] = field(default_factory=list)
    confidence: float = 0.0
    tiebroken: bool = False
    reason: str = ""


def _build_intent_prompt(
    question: str, history: list[dict[str, str]] | None,
) -> str:
    """Build the user-side message for the intent-detector Claude
    call.  Shared between the legacy ``_detect_intent`` and v2 so
    the two paths converge on the same prompt."""
    if history:
        last = history[-1]
        return (
            f"PRIOR: Q: {last.get('question','')} "
            f"A: {last.get('answer','')[:200]}\n"
            f"NEW QUESTION: {question}"
        )
    return question


def _apply_intent_tiebreak(
    primary: str, ranking: list[tuple[str, float]], confidence: float,
) -> tuple[str, bool]:
    """When the primary's confidence is below the threshold AND
    ``diagram`` appears in positions 0–2 of the ranking, swap it
    into primary.  Handles the "show setup and explain wiring"
    class where the model's first pick is ``setup`` but the user
    explicitly asked for a visual.

    Returns ``(chosen_primary, tiebroken_flag)``."""
    if primary == "diagram":
        return primary, False
    if confidence >= _cfg.INTENT_V2_TIEBREAK_THRESHOLD:
        return primary, False
    top2 = [lbl for lbl, _ in ranking[:3] if lbl == "diagram"]
    if top2:
        return "diagram", True
    return primary, False


def _detect_intent_v2(
    question: str, history: list[dict[str, str]] | None = None,
) -> IntentDecision:
    """Ranked-list intent detection with tie-break."""
    skill = skills.get_skill("detect_intent.md")
    if skill is None:
        logger.warning("detect_intent.md missing — defaulting to 'question'")
        return IntentDecision(primary="question", confidence=0.0)

    result = claude.call_tool_use(
        system=skill.body_markdown,
        user=_build_intent_prompt(question, history),
        tool=_INTENT_TOOL_V2,
        max_tokens=200,   # ranked-list output is longer than v1
        temperature=0.0,
    )
    if not isinstance(result, dict):
        return IntentDecision(primary="question", confidence=0.0)

    raw_intents = result.get("intents") or []
    ranking: list[tuple[str, float]] = []
    for entry in raw_intents:
        if not isinstance(entry, dict):
            continue
        label = str(entry.get("label", "")).strip().lower()
        if label not in _VALID_INTENTS:
            continue
        try:
            conf = float(entry.get("confidence", 0.0))
        except (TypeError, ValueError):
            conf = 0.0
        # Clamp defensively — schema enforces [0,1] but Claude has
        # been known to produce out-of-range values.
        conf = max(0.0, min(1.0, conf))
        ranking.append((label, conf))

    if not ranking:
        # Model returned something but no valid intents survived the
        # filter — fall back to question, same as v1's else branch.
        return IntentDecision(primary="question", confidence=0.0)

    # Model may not have sorted; enforce primary-first by confidence.
    ranking.sort(key=lambda lc: -lc[1])
    primary_label, primary_conf = ranking[0]
    chosen, tiebroken = _apply_intent_tiebreak(
        primary_label, ranking, primary_conf,
    )

    return IntentDecision(
        primary=chosen,
        ranking=ranking,
        confidence=primary_conf,
        tiebroken=tiebroken,
        reason=str(result.get("primary_reason") or "").strip(),
    )


def _detect_intent(question: str, history: list[dict[str, str]] | None = None) -> str:
    """Route to v2 when ``INTENT_V2_ENABLED``; legacy single-string
    classifier otherwise.  Returns the legacy string shape so the
    caller doesn't change based on the flag."""
    if _cfg.INTENT_V2_ENABLED:
        return _detect_intent_v2(question, history).primary

    skill = skills.get_skill("detect_intent.md")
    if skill is None:
        logger.warning("detect_intent.md missing — defaulting to 'question'")
        return "question"
    result = claude.call_tool_use(
        system=skill.body_markdown,
        user=_build_intent_prompt(question, history),
        tool=_INTENT_TOOL,
        max_tokens=50,
        temperature=0.0,
    )
    if result is None:
        return "question"
    intent = str(result.get("intent", "question")).strip().lower()
    return intent if intent in _VALID_INTENTS else "question"
