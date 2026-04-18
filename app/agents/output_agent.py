"""
Output-type agent.

Picks the final artifact family (TEXT / FLOWCHART / DIAGRAM / CALCULATOR /
CONFIGURATOR / CARD / CLARIFICATION) for a query **before** the Responder
runs.  This is the Phase-3 inversion of the legacy flow — today's
``services/output_classifier.py`` runs AFTER the answer and retrofits an
artifact to already-written prose.  Here we decide up front so the
Responder knows what shape to produce.

Strategy (§5 of the refactor plan):

1. **Rule-first**: keyword table maps query → (intent, output_type).
   Covers ~80% of queries at ~1 ms, zero LLM.
2. **LLM fallback** (stub in this phase): when no rule matches, return
   a generic (intent=GENERAL, output_type=TEXT) pair.  Phase 4 can
   slot in a tiny Haiku call here; the interface is already in place.

Inputs
------
    classify(question: str) -> OutputDecision

Outputs
-------
    OutputDecision(intent, output_type, confidence, source)

The Planner calls this function to seed its own (intent, output_type)
fields, then can override based on LLM reasoning in Phase 3 enforce mode.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.schemas.agent import Intent, OutputType

# ── Output decision ──────────────────────────────────────────────────────────

@dataclass
class OutputDecision:
    intent: Intent
    output_type: OutputType
    confidence: float         # 0..1
    source: str               # "rule" | "llm" | "fallback"
    matched_rule: str | None = None


# ── Rule table ──────────────────────────────────────────────────────────────
# Order matters — first match wins.  Keep patterns tight to avoid
# cross-contamination (e.g. "safety settings" should match safety first).

_SETUP_NOUN_RE = re.compile(r"\b(settings|setup|voltage|wire speed|wfs|amperage)\b", re.I)
_SETUP_FOR_RE = re.compile(r"\bfor\b", re.I)
_SETUP_MATERIAL_RE = re.compile(r"\b(?:\d+/\d+|\d+|mild|aluminum|aluminium|stainless|flux|steel|thickness|inch)\b", re.I)


def _matches_setup_for_material(q: str) -> bool:
    """Detector for setup queries: a setup noun plus a material token.

    The bridging preposition (``for`` / ``on`` / ``with``) is no longer
    required — real queries like ``1/8 inch aluminum TIG setup`` drop it
    entirely, and requiring it dropped those queries into the general
    fallback (so ``run_configurator`` was never scheduled).
    """
    return bool(_SETUP_NOUN_RE.search(q) and _SETUP_MATERIAL_RE.search(q))


_RULES: list[tuple[str, object, Intent, OutputType]] = [
    # Safety — always first so e.g. "safety settings for gas" doesn't hit setup.
    ("safety.ppe",            re.compile(r"\b(ppe|shades?|respirators?|gloves?|welding helmet|welding jacket|safety glass(?:es)?)\b", re.I),
        Intent.SAFETY, OutputType.TEXT),
    ("safety.hazard",         re.compile(r"\b(dangers?|warnings?|hazards?|cautions?|precautions?|shocks?|fumes?|burns?|combustib\w+|pacemakers?|outdoor use|grounding|arc flash|arc eye)\b", re.I),
        Intent.SAFETY, OutputType.TEXT),
    # "Is it safe to...", "safety steps for...", "safely weld..." — generic
    # safety-flagged queries that don't hit the PPE/hazard vocabularies above.
    ("safety.general",         re.compile(r"\b(is it safe|safe(?:ly)? to|safety (?:steps?|notes?|tips?|check|checklist|procedure|sections?)|safety)\b", re.I),
        Intent.SAFETY, OutputType.TEXT),

    # Explicit image / diagram reference — "explain the X on page Y", "show me",
    # "what's in the figure".  Must run before polarity.diagram so "explain the
    # wiring schematic" is treated as an image request, not a polarity query.
    ("image.figure",          re.compile(r"\b(?:explain the|show me|what'?s in the)\s+(?:\w+\s+){0,2}(?:figure|image|diagram|picture|photo|chart|schematic)\b|\b(?:figure|image|diagram) on page\b", re.I),
        Intent.IMAGE_EXPLAIN, OutputType.TEXT),

    # Duty cycle (calculator)
    ("duty_cycle.math",       re.compile(r"\b(duty[- ]cycle|duration of use|continuous use|rest time|how long can i weld)\b", re.I),
        Intent.DUTY_CYCLE, OutputType.CALCULATOR),

    # Polarity / socket setup (diagram)
    ("polarity.diagram",      re.compile(r"\b(polarity|dcep|dcen|electrode (?:positive|negative)|which socket|ground clamp socket|wiring (?:schematic|diagram))\b", re.I),
        Intent.SETUP, OutputType.DIAGRAM),

    # Settings matrices (configurator) — noun + "for" + material, allowing
    # intermediate tokens so "voltage should I use for 1/4 inch steel" matches.
    ("setup.for_material",    "__setup_for_material__",
        Intent.SETUP, OutputType.CONFIGURATOR),
    ("setup.gas_flow",        re.compile(r"\b(scfh|cfh|gas flow|shielding gas (?:rate|flow))\b", re.I),
        Intent.SETUP, OutputType.CARD),
    ("setup.tension",         re.compile(r"\b(feed tension|tensioner|drive roll tension|wire tension)\b", re.I),
        Intent.SETUP, OutputType.CARD),
    ("setup.current_range",   re.compile(r"\b(current range|amperage range|welding range|max(?:imum)? amperage|min(?:imum)? current)\b", re.I),
        Intent.SETUP, OutputType.CARD),

    # Troubleshooting (flowchart)
    ("troubleshooting.symptom", re.compile(r"\b(not feeding|not welding|won'?t feed|won'?t weld|won'?t start|won'?t ignite|porosity|spatter|bird'?s? nest|birdnest|burn[- ]through|undercut|not adhering|no arc|arc won'?t|lcd (?:does not|won'?t) light|weak arc|buzz\w*|humm?\w*|rattl\w*|making (?:a |an )?(?:weird |strange |odd )?(?:sound|noise))\b", re.I),
        Intent.TROUBLESHOOTING, OutputType.FLOWCHART),
    ("troubleshooting.general", re.compile(r"\b(troubleshoot\w*|problem|issue with|fix\s+(?:my|the)|what'?s wrong|why (?:does|is)|overheat\w*)\b", re.I),
        Intent.TROUBLESHOOTING, OutputType.FLOWCHART),

    # (image.figure moved to top of table above for rule priority)

    # Specs queries
    ("specs.spec",            re.compile(r"\b(specification\w*|rated|maximum ocv|weldable material|wire (?:size|capacity|spool))\b", re.I),
        Intent.SPECS, OutputType.CARD),
]


# ── Public API ──────────────────────────────────────────────────────────────

def classify(question: str) -> OutputDecision:
    """
    Return an (intent, output_type) decision for the query.

    Rule-first: every match cuts off further rule evaluation.  When no
    rule matches, fall back to (GENERAL, TEXT) with low confidence — the
    caller can escalate to an LLM classifier if desired.
    """
    q = (question or "").strip()
    if not q:
        return OutputDecision(
            intent=Intent.GENERAL, output_type=OutputType.TEXT,
            confidence=0.0, source="fallback",
        )

    for rule_name, pattern, intent, output_type in _RULES:
        # Sentinel dispatch for rules that can't be expressed as a single regex.
        if pattern == "__setup_for_material__":
            matched = _matches_setup_for_material(q)
        else:
            matched = pattern.search(q) is not None
        if matched:
            return OutputDecision(
                intent=intent,
                output_type=output_type,
                confidence=0.85,               # rule match — fairly high
                source="rule",
                matched_rule=rule_name,
            )

    return OutputDecision(
        intent=Intent.GENERAL,
        output_type=OutputType.TEXT,
        confidence=0.40,
        source="fallback",
    )
