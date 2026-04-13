"""
Phase 10 — Output Type Classifier.

Determines the best artifact format for a question+answer pair so the
artifact generator can produce the right output type without wasting tokens
on the wrong format.

Classification is two-pass:
  Pass 1 — fast keyword matching (no API call, ~0 ms)
  Pass 2 — Claude-assisted disambiguation for genuinely ambiguous questions

Output types
------------
  diagram       → Mermaid graph LR   (wiring, connections, polarity, setup)
  flowchart     → Mermaid flowchart TD (troubleshooting, decision trees)
  calculator    → React component    (duty cycle, amps, voltage, formulas)
  configurator  → React component    (multi-input: process + material + thickness → settings)
  card          → JSON table         (specs, comparisons, lists)
  text          → plain text         (simple facts, fallback)

Public API
----------
  classify_output_type(question: str, answer: str) → str
"""

from __future__ import annotations

import re

# ── Keyword rule sets ─────────────────────────────────────────────────────────
# Each rule: (output_type, must_match_any_of_these_patterns)
# Patterns are matched case-insensitively against the question.

_RULES: list[tuple[str, list[str]]] = [
    # Flowchart first — troubleshooting intent is high-priority
    (
        "flowchart",
        [
            r"\btroubl",          # troubleshoot / troubleshooting
            r"\bporosity\b",
            r"\bspatter\b",
            r"\bwon'?t\b",
            r"\bnot working\b",
            r"\bno (arc|gas|wire|feed)\b",
            r"\bwhy (is|does|won'?t|isn'?t)",
            r"\bdiagnos",
            r"\bfault\b",
            r"\berror\b",
            r"\bissue\b",
            r"\bproblem\b",
            r"\bcheck (if|the|that|whether)",
            r"\bfix\b",
        ],
    ),
    # Diagram — wiring / connection / polarity before configurator
    # (polarity/DCEN/connect signals are unambiguous; checked early)
    (
        "diagram",
        [
            r"\bpolarit",
            r"\bdcen\b",
            r"\bdcep\b",
            r"\bwiring\b",        # "wiring diagram", "wiring setup" — NOT "wire diameter"
            r"\bcable\b",
            r"\bsocket\b",
            r"\bterminal\b",
            r"\bground(ing)?\b",
            r"\bwork ?lead\b",
            r"\btorch\b",
            r"\belectrode\b",
            r"\bback ?side\b",
            r"\bfront panel\b",
            r"\bhow (do i |should i )?connect\b",
        ],
    ),
    # Calculator — numeric / formula questions
    (
        "calculator",
        [
            r"\bduty cycle\b",
            r"\bcurrent range\b",
            r"\bvoltage.*(range|setting|level)",
            r"\bwire speed\b",
            r"\bamperage\b",
            r"\bhow many amps?\b",
            r"\bat \d+ ?[aA]\b",           # "at 200A", "at 150 A"
            r"\b\d+ ?[aA]mp",
            r"\bcalculate\b",
            r"\bformula\b",
            r"\brated (output|current|power)\b",
        ],
    ),
    # Configurator — multi-input setup questions
    (
        "configurator",
        [
            r"\bsettings? for\b",
            r"\bparameters? for\b",
            r"\bhow (do i |should i )?set ?up\b",
            r"\bwhat (settings?|parameters?).*(mig|tig|stick|flux)",
            r"\brecommend.*(setting|voltage|amperage|wire speed)",
            r"\b(mig|tig|stick).*(steel|aluminum|stainless|thickness|gauge)\b",
            r"\b(steel|aluminum|stainless).*(mig|tig|stick)\b",
            r"\bweld.*(1\/[0-9]|[0-9]+mm|[0-9]+ ?(ga|gauge|inch|mm))\b",
        ],
    ),
    # Card — spec lists, comparisons, tables
    (
        "card",
        [
            r"\blist\b",
            r"\bwhat (wire|sizes?|diameters?|types?|modes?)\b",
            r"\bsupport(ed|s)\b",
            r"\bspecification",
            r"\bcompare\b",
            r"\bdifference between\b",
            r"\bwhat (are|is) the (maximum|minimum|rated|supported)\b",
            r"\bcompatible\b",
            r"\brange of\b",
            r"\bfeatures?\b",
        ],
    ),
]

# Questions below this length are almost always simple facts
_SHORT_QUESTION_TOKENS = 5


# ── Pass 1: Keyword classifier ────────────────────────────────────────────────

def _keyword_classify(question: str) -> str | None:
    """
    Return the first matching output type, or None if ambiguous.
    Rules are evaluated in priority order (flowchart > configurator > calculator
    > diagram > card).
    """
    q = question.lower()
    for output_type, patterns in _RULES:
        for pat in patterns:
            if re.search(pat, q):
                return output_type
    return None


# ── Pass 2: Claude-assisted disambiguation ────────────────────────────────────

def _claude_classify(question: str, answer: str) -> str:
    """
    Ask Claude to pick the best output type when keyword matching fails.
    Uses a minimal prompt — no context needed, just classification.
    """
    try:
        import anthropic
        from app.config import ANTHROPIC_API_KEY

        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        prompt = (
            "You are classifying a question about a welding machine manual.\n\n"
            f"Question: {question}\n"
            f"Answer summary: {answer[:200]}\n\n"
            "Pick exactly ONE output type from this list:\n"
            "- diagram (wiring, connections, physical setup)\n"
            "- flowchart (troubleshooting, decision steps)\n"
            "- calculator (numeric specs, duty cycle, formulas)\n"
            "- configurator (multi-input settings: process + material + thickness)\n"
            "- card (spec list, comparison table)\n"
            "- text (simple fact, definition)\n\n"
            "Reply with only the single word output type, nothing else."
        )
        response = client.messages.create(
            model="claude-haiku-4-5",
            max_tokens=10,
            messages=[{"role": "user", "content": prompt}],
        )
        result = response.content[0].text.strip().lower()
        valid = {"diagram", "flowchart", "calculator", "configurator", "card", "text"}
        return result if result in valid else "text"
    except Exception:
        return "text"


# ── Public API ────────────────────────────────────────────────────────────────

def classify_output_type(question: str, answer: str = "") -> str:
    """
    Classify a question into the best artifact output type.

    Returns one of: diagram | flowchart | calculator | configurator | card | text
    """
    # Very short questions are almost always simple facts
    if len(question.split()) <= _SHORT_QUESTION_TOKENS:
        kw = _keyword_classify(question)
        return kw if kw else "text"

    # Pass 1 — keyword matching (fast)
    kw = _keyword_classify(question)
    if kw:
        return kw

    # Pass 2 — Claude disambiguation (only when keyword matching fails)
    return _claude_classify(question, answer)
