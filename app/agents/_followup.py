"""Phase Y-4 — follow-up / continuation detector.

Pure function (no I/O) that classifies whether the current question
is a follow-up to the previous turn, using only the query text +
the in-memory session state loaded at run_turn step 0.

Shared between:
  * Planner (Y-5) — Path A (``memory_followup``) promotes confidence
    and inherits the previous matched_rule + parameters.
  * Reasoner (Y-9) — Claude can consult the classification through
    the memory tool to decide whether to call ``memory.view``.

Scoring
-------
Five independent cue classes, each contributing 0.25 confidence up
to a 1.0 cap.  Gates:
  * ``confidence >= 0.5`` — treated as a follow-up at all.
  * ``confidence >= 0.7`` — Path A promotion (rule matches still win
    UNLESS the current classify() is ``general`` fallback).
  * ``confidence >= 0.9`` — can override a weak rule match when the
    current classify() landed on the ``general`` fallback rule.

Parameters
----------
``inherited_parameters`` is a deep-merge of the memory's
``last_parameters`` with any new values the current query mentions.
New values override; missing values are inherited.  This is what
makes "what about 1/4 inch steel?" work — ``thickness`` is new, the
rest inherit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any


# ── Cue regexes ─────────────────────────────────────────────────────────────

# Pronoun-heavy openings — the query leads with a referential phrase
# that only makes sense given prior context.
_PRONOUN_OPEN_RE = re.compile(
    r"^\s*(?:"
    r"what about|how about|and\s+(?:for|what about|how about|then|if)|"
    r"what if|same\s+(?:for|thing|question)|similar|instead|"
    r"but\s+(?:for|with|what about)"
    r")\b",
    re.I,
)

# Referential continuation — "continue", "more", "keep going", etc.
_REFERENTIAL_RE = re.compile(
    r"\b(?:"
    r"continue|keep\s+going|go\s+on|tell\s+me\s+more|"
    r"and\s+then|what(?:'s| is)\s+next|more\s+(?:on|about|details?)|"
    r"elaborate|expand"
    r")\b",
    re.I,
)

# Chip-bracket tokens — ``[process=TIG]`` etc.  Phase X-5's format.
_BRACKET_TOKEN_RE = re.compile(
    r"\[(process|material|thickness|voltage)\s*=\s*([^\]]+)\]",
    re.I,
)

# Free-form parameter values — used for parameter-swap detection
# when the user says "for TIG" or "on 1/4 inch steel" mid-sentence.
_FREE_PROCESS_RE   = re.compile(r"\b(TIG|MIG|Stick|SMAW|FCAW|flux[- ]cored)\b", re.I)
_FREE_MATERIAL_RE  = re.compile(r"\b(mild\s+steel|stainless\s+steel|stainless|aluminum|aluminium|steel|flux)\b", re.I)
_FREE_THICKNESS_RE = re.compile(r"\b(\d+/\d+(?:\s+inch|\")|\d+\s*(?:gauge|ga)|\d+\s*(?:inch|in|mm)\b)", re.I)
_FREE_VOLTAGE_RE   = re.compile(r"\b(\d+\s*(?:v(?:ac|olts?)?|VAC))\b", re.I)

# Recency window — memory older than this doesn't count as "recent
# context" for the short-query cue.
_RECENT_CONTEXT_WINDOW = timedelta(minutes=10)

# Short-query threshold (tokens).
_SHORT_QUERY_MAX_TOKENS = 6


# ── Public API ──────────────────────────────────────────────────────────────

@dataclass
class FollowupClassification:
    """The detector's verdict + inherited context for the planner."""
    is_followup: bool
    confidence: float
    signals: list[str] = field(default_factory=list)
    # Merged parameters: memory's last_parameters + any new values
    # extracted from the current query.  New values override; missing
    # values inherit.  Keys: ``process | material | thickness | voltage``.
    inherited_parameters: dict[str, str] = field(default_factory=dict)
    inherited_intent: str | None = None
    inherited_matched_rule: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_followup":           bool(self.is_followup),
            "confidence":            round(float(self.confidence), 4),
            "signals":               list(self.signals),
            "inherited_parameters":  dict(self.inherited_parameters),
            "inherited_intent":      self.inherited_intent,
            "inherited_matched_rule": self.inherited_matched_rule,
        }


def detect_followup(question: str, memory: Any) -> FollowupClassification:
    """Classify ``question`` against ``memory`` (a MemorySnapshot).

    Returns an always-valid ``FollowupClassification``.  An empty
    memory + vanilla question returns ``is_followup=False,
    confidence=0.0, signals=[], inherited_parameters={}``.
    """
    q = question or ""
    state: dict[str, Any] = {}
    if memory is not None and getattr(memory, "session_state", None):
        state = dict(memory.session_state or {})

    last_parameters = dict(state.get("last_parameters") or {})
    current_parameters = _extract_parameters(q)
    bracket_tokens = dict(_extract_bracket_tokens(q))

    signals: list[str] = []
    confidence = 0.0

    # Cue 1 — pronoun-heavy opening.
    if _PRONOUN_OPEN_RE.search(q):
        signals.append("pronoun_open")
        confidence += 0.25

    # Cue 2 — referential continuation phrase.
    if _REFERENTIAL_RE.search(q):
        signals.append("referential")
        confidence += 0.25

    # Cue 3 — short query + recent memory context.
    tokens = [t for t in q.split() if t.strip()]
    if len(tokens) <= _SHORT_QUERY_MAX_TOKENS and _has_recent_state(state):
        signals.append("short_query_with_recent_context")
        confidence += 0.25

    # Cue 4 — dangling parameter (chip bracket tokens with little else).
    non_bracket_tokens = [t for t in tokens if "[" not in t and "]" not in t]
    if bracket_tokens and len(non_bracket_tokens) <= 4:
        signals.append("dangling_parameter")
        confidence += 0.25

    # Cue 5 — parameter-swap: current query names a new value in a
    # parameter axis the previous turn carried.
    swapped_axes = [
        axis for axis, value in current_parameters.items()
        if axis in last_parameters and last_parameters[axis].lower() != value.lower()
    ]
    if swapped_axes:
        signals.append("parameter_swap:" + ",".join(sorted(swapped_axes)))
        confidence += 0.25

    # Cap confidence at 1.0.  Each cue adds 0.25 but multiple can
    # stack beyond the threshold; clip so the planner's gates
    # behave predictably.
    if confidence > 1.0:
        confidence = 1.0

    # Inheritance — new values win per axis, missing inherit.
    inherited: dict[str, str] = {}
    inherited.update(last_parameters)
    inherited.update(bracket_tokens)
    inherited.update(current_parameters)

    return FollowupClassification(
        is_followup=bool(confidence >= 0.5),
        confidence=confidence,
        signals=signals,
        inherited_parameters=inherited,
        inherited_intent=state.get("last_intent"),
        inherited_matched_rule=state.get("last_matched_rule"),
    )


# ── Internal helpers ────────────────────────────────────────────────────────

def _has_recent_state(state: dict[str, Any]) -> bool:
    """True when ``state.last_updated`` is within the recency window."""
    if not state.get("last_intent"):
        return False
    last_updated = state.get("last_updated")
    if not last_updated:
        # No timestamp = treat as recent (the planner's precedence
        # rules still prevent over-application — confidence < 0.7
        # leaves rule matches unaffected).
        return True
    try:
        if isinstance(last_updated, str):
            ts = datetime.fromisoformat(last_updated.replace("Z", "+00:00"))
        elif isinstance(last_updated, datetime):
            ts = last_updated
        else:
            return True  # unparseable — fail open, same as no timestamp
        now = datetime.now(timezone.utc)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (now - ts) <= _RECENT_CONTEXT_WINDOW
    except Exception:
        return True


def _extract_bracket_tokens(question: str) -> dict[str, str]:
    """Extract ``[axis=value]`` bracket tokens (Phase X-5 chip format)."""
    out: dict[str, str] = {}
    for m in _BRACKET_TOKEN_RE.finditer(question or ""):
        axis = m.group(1).lower()
        value = m.group(2).strip()
        if axis and value:
            out[axis] = value
    return out


def _extract_parameters(question: str) -> dict[str, str]:
    """Extract free-form + bracket parameters from the current query.

    Bracket tokens take precedence over free-form matches so chip-
    resumed queries don't double-count.
    """
    out: dict[str, str] = {}
    q = question or ""

    pm = _FREE_PROCESS_RE.search(q)
    if pm:
        out["process"] = pm.group(1)
    mm = _FREE_MATERIAL_RE.search(q)
    if mm:
        out["material"] = mm.group(1)
    tm = _FREE_THICKNESS_RE.search(q)
    if tm:
        out["thickness"] = tm.group(1)
    vm = _FREE_VOLTAGE_RE.search(q)
    if vm:
        out["voltage"] = vm.group(1)

    # Bracket tokens overwrite free-form (chips are more explicit).
    out.update(_extract_bracket_tokens(q))
    return out
