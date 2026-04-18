"""
Verifier — Prompt C (§7.3 of the refactor plan).

Checks two things against the Responder's draft:

  1. **Grounding.**  Every numeric value in ``answer_text`` must map to a
     ``data_hits[]`` entry in Evidence.  Every factual claim should
     match a cited ``chunk_id``.  Ungrounded numeric spans cause
     :class:`VerdictAction.REDO` on the first failure and
     :class:`VerdictAction.CLARIFY` / ACCEPT-with-low-confidence on
     subsequent failures.
  2. **Safety.**  For intent ∈ {safety, duty_cycle, setup} the response
     must contain a verbatim safety callout from the Evidence's
     ``data_hits`` of tool ``lookup_safety``.  If the Responder stripped
     or paraphrased the callout, the Verifier returns BLOCK.

Two execution modes
-------------------

* **Rule-based** (default) — pure Python checks; zero LLM calls; ~1 ms.
  Deterministic and cheap, good for 95% of queries.
* **LLM fallback** — when the rule path flags ambiguity (e.g. a numeric
  value that looks grounded but wasn't cited explicitly), a Haiku call
  via :func:`app.agents._llm.call_tool_use` produces the authoritative
  verdict.  Stubbed in Phase 4 — the hook is live but returns
  ``None`` so the rule path decides alone.

The Verifier never raises.  Any internal exception returns
:func:`app.schemas.agent.verifier_unavailable`, which the Orchestrator
interprets as "serve the response but downgrade confidence" per §8.1.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from app.schemas.agent import (
    Citation,
    Evidence,
    EvidenceDataHit,
    Intent,
    Plan,
    Response,
    Verification,
    VerdictAction,
    verifier_unavailable,
)

logger = logging.getLogger(__name__)


# ── Regex scanners ──────────────────────────────────────────────────────────
# Numeric tokens we treat as "must be grounded": amperage, voltage, percent
# duty cycle, minutes, wire-feed speed, SCFH.
_NUMERIC_TOKEN_RE = re.compile(
    r"""
    (?<![\w.])                                  # token boundary (no preceding \w or .)
    (?P<value>\d+(?:\.\d+)?)                    # the number
    \s*
    (?P<unit>%|a\b|amps?\b|amperage\b|v\b|vac\b|volts?\b|
             min(?:utes?)?\b|ipm\b|scfh\b|cfh\b|foot\b|feet\b|inches?\b|in\b)
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Severity prefixes that must survive verbatim in safety answers.
_SAFETY_PREFIX_RE = re.compile(r"\b(NOTE|CAUTION|WARNING|DANGER)\s*[:!]", re.IGNORECASE)


SAFETY_SENSITIVE_INTENTS = frozenset({
    Intent.SAFETY,
    Intent.DUTY_CYCLE,
    Intent.SETUP,
})


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


# ── Numeric grounding check ─────────────────────────────────────────────────

def _collect_data_hit_numbers(evidence: Evidence) -> set[str]:
    """
    Walk every ``data_hits[]`` payload and collect every numeric token.
    Returns a set of string tokens such as ``"25%"`` / ``"115 a"`` so the
    grounding test can check for substring presence after normalisation.
    """
    tokens: set[str] = set()
    for hit in evidence.data_hits:
        _walk_numbers(hit.payload, tokens)
    return tokens


def _walk_numbers(node: Any, acc: set[str]) -> None:
    if isinstance(node, dict):
        for v in node.values():
            _walk_numbers(v, acc)
    elif isinstance(node, list):
        for v in node:
            _walk_numbers(v, acc)
    elif isinstance(node, (int, float)):
        acc.add(str(node))
        # Also add common string forms: "25", "25.0", "25%" handled by caller.
    elif isinstance(node, str):
        # Extract every numeric+unit token from raw strings in data_hits.
        for m in _NUMERIC_TOKEN_RE.finditer(node):
            acc.add(f"{m.group('value')} {m.group('unit').lower()}".strip())
            acc.add(m.group("value"))


def _numeric_spans_in_answer(answer_text: str) -> list[tuple[str, str]]:
    """Return ``[(value, unit), …]`` for every numeric token in the draft."""
    out: list[tuple[str, str]] = []
    for m in _NUMERIC_TOKEN_RE.finditer(answer_text or ""):
        out.append((m.group("value"), m.group("unit").lower()))
    return out


def _chunk_text_contains(evidence: Evidence, token: str) -> bool:
    needle = token.lower()
    for c in evidence.chunks:
        if needle in c.text.lower():
            return True
    return False


def _canonical_numbers(value: str) -> set[str]:
    """Return canonical equivalents of a numeric string.

    "25"   → {"25", "25.0"}
    "25.0" → {"25", "25.0"}
    "25.5" → {"25.5"}

    Used so that a data-hit holding the integer ``25`` also grounds an
    answer that writes ``25.0%``.
    """
    variants = {value}
    try:
        if "." in value:
            num = float(value)
            if num.is_integer():
                variants.add(str(int(num)))
        else:
            num = int(value)
            variants.add(f"{num}.0")
    except (TypeError, ValueError):
        pass
    return variants


def _data_hit_tokens_contains(data_hit_tokens: set[str], value: str, unit: str) -> bool:
    """Return True if the (value, unit) pair matches any known data-hit token."""
    norm_unit = unit.lower().strip()
    variants = _canonical_numbers(value)

    # Strip whitespace from token set once so we can probe both forms.
    compact = {t.replace(" ", "") for t in data_hit_tokens}

    for v in variants:
        if v in data_hit_tokens:
            return True
        pair = f"{v} {norm_unit}".strip()
        if pair in data_hit_tokens:
            return True
        if pair.replace(" ", "") in compact:
            return True
    return False


def _grounding_check(
    response: Response, evidence: Evidence,
) -> tuple[bool, list[str]]:
    """Return ``(grounded, ungrounded_spans)``.

    An answer is grounded when every numeric token in ``answer_text`` is
    either (a) present in a ``data_hits[]`` payload, or (b) present
    verbatim in an evidence chunk text.
    """
    data_hit_tokens = _collect_data_hit_numbers(evidence)
    ungrounded: list[str] = []
    for value, unit in _numeric_spans_in_answer(response.answer_text):
        pair = f"{value} {unit}"
        if _data_hit_tokens_contains(data_hit_tokens, value, unit):
            continue
        if _chunk_text_contains(evidence, pair) or _chunk_text_contains(evidence, value):
            continue
        ungrounded.append(pair.strip())

    return (not ungrounded, ungrounded)


# ── Safety check ────────────────────────────────────────────────────────────

def _collect_safety_text(evidence: Evidence) -> list[str]:
    """Extract verbatim_text from every lookup_safety data_hit, if any."""
    texts: list[str] = []
    for hit in evidence.data_hits:
        if hit.tool != "lookup_safety":
            continue
        payload = hit.payload or {}
        if "text_verbatim" in payload and isinstance(payload["text_verbatim"], str):
            texts.append(payload["text_verbatim"])
        for row in (payload.get("matches") or []):
            if isinstance(row, dict) and isinstance(row.get("text_verbatim"), str):
                texts.append(row["text_verbatim"])
    return texts


def _safety_check(
    response: Response, evidence: Evidence, plan: Plan,
) -> tuple[bool, list[str]]:
    """Return ``(safety_ok, missing_safety_notes)``.

    For a safety-sensitive intent:
      * If the Evidence carries a ``lookup_safety`` hit, at least one of
        those verbatim texts must appear in ``answer_text`` OR in
        ``response.safety_notes``.
      * If the Responder paraphrased the callout (answer contains the
        keyword but not the verbatim substring), BLOCK.
    """
    if plan.intent not in SAFETY_SENSITIVE_INTENTS:
        return (True, [])

    safety_texts = _collect_safety_text(evidence)
    if not safety_texts:
        return (True, [])

    answer = response.answer_text or ""
    combined_answer = answer + "\n" + "\n".join(response.safety_notes or [])

    missing: list[str] = []
    for verbatim in safety_texts:
        if not verbatim:
            continue
        if verbatim in combined_answer:
            return (True, [])
        # Verbatim absent — check for a *paraphrased* version (keyword
        # overlap > threshold) which indicates a dropped prefix.
        paraphrased = _looks_paraphrased(verbatim, combined_answer)
        if paraphrased:
            missing.append(verbatim[:80] + ("…" if len(verbatim) > 80 else ""))

    if missing:
        return (False, missing)
    # No verbatim match but no paraphrase detected either — the Responder
    # simply didn't mention the callout.  Treat as missing for
    # safety-sensitive intents.
    return (False, [safety_texts[0][:80] + ("…" if len(safety_texts[0]) > 80 else "")])


def _looks_paraphrased(verbatim: str, answer: str) -> bool:
    """Cheap overlap heuristic: ≥50% of the verbatim's informative tokens
    appear in ``answer`` but the verbatim is not present as a substring."""
    info_tokens = [
        t.strip(".,;:!?\"'()")
        for t in verbatim.lower().split()
        if len(t) > 3
    ]
    if not info_tokens:
        return False
    answer_low = answer.lower()
    hits = sum(1 for t in info_tokens if t in answer_low)
    return hits >= max(3, len(info_tokens) // 2)


# ── Decision helper ─────────────────────────────────────────────────────────

def _decide_action(
    *,
    grounded: bool,
    ungrounded_spans: list[str],
    safety_ok: bool,
    evidence_is_thin: bool,
    has_any_chunk: bool = False,
    redo_attempt: int,
    max_redos: int,
) -> tuple[VerdictAction, str]:
    """Map the signals into a :class:`VerdictAction`.

    Order of checks matters: safety failures trump everything else, then
    grounding, then thin evidence. If the grounding check passed against
    chunk text alone (``grounded=True`` with at least one chunk present),
    the evidence is good enough for the specific answer even when the
    Orchestrator's ``is_thin`` heuristic would otherwise flag the turn —
    a below-threshold chunk that literally contains the cited numeric is
    not "insufficient" for this answer.
    """
    if not safety_ok:
        return VerdictAction.BLOCK, "safety_callout_missing_or_paraphrased"
    if evidence_is_thin and not (grounded and has_any_chunk):
        return VerdictAction.CLARIFY, "evidence_insufficient"
    if not grounded:
        if redo_attempt < max_redos:
            return VerdictAction.REDO, "ungrounded_numeric_spans"
        return VerdictAction.ACCEPT, "ungrounded_spans_after_max_redos"
    return VerdictAction.ACCEPT, "grounded_and_safety_ok"


# ── Public entry point ──────────────────────────────────────────────────────

def verify(
    response: Response,
    evidence: Evidence,
    plan: Plan,
    *,
    redo_attempt: int = 0,
    max_redos: int | None = None,
    use_llm_fallback: bool = False,
) -> Verification:
    """
    Produce a :class:`Verification` for ``response``.

    Parameters
    ----------
    response
        The Responder's draft.
    evidence
        Evidence the Responder saw.
    plan
        Planner output — supplies intent (for safety policy) and skill.
    redo_attempt
        0 on first call; 1 after a REDO; used by the decision matrix
        to escalate the second failure to ACCEPT-with-low-confidence
        instead of looping forever.
    max_redos
        Defaults to :data:`app.config.VERIFIER_MAX_REDOS`.
    use_llm_fallback
        When True, an LLM tool_use verdict overrides the rule-based
        decision on ambiguous cases.  Phase 4 wires the hook but the
        implementation is a stub returning None.

    Never raises — on internal error returns :func:`verifier_unavailable`.
    """
    from app import config as _cfg

    t0 = time.monotonic()
    try:
        mr = _cfg.VERIFIER_MAX_REDOS if max_redos is None else int(max_redos)
        grounded, ungrounded = _grounding_check(response, evidence)
        safety_ok, missing_safety = _safety_check(response, evidence, plan)
        thin = evidence.is_thin()
        action, reason = _decide_action(
            grounded=grounded, ungrounded_spans=ungrounded,
            safety_ok=safety_ok,
            evidence_is_thin=thin,
            has_any_chunk=bool(evidence.chunks),
            redo_attempt=redo_attempt, max_redos=mr,
        )
        source = "rule"
        if use_llm_fallback:
            llm_action = _llm_refine(response, evidence, plan)
            if llm_action is not None:
                action, reason = llm_action
                source = "llm"
        return Verification(
            action=action,
            grounded=grounded,
            safety_ok=safety_ok,
            ungrounded_spans=ungrounded,
            missing_safety_notes=missing_safety,
            reason=reason,
            source=source,
            latency_ms=int((time.monotonic() - t0) * 1000),
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.exception("Verifier raised: %s", exc)
        v = verifier_unavailable(reason=f"exception:{type(exc).__name__}")
        v.latency_ms = int((time.monotonic() - t0) * 1000)
        return v


# ── LLM fallback stub ───────────────────────────────────────────────────────

def _llm_refine(
    response: Response,
    evidence: Evidence,
    plan: Plan,
) -> tuple[VerdictAction, str] | None:
    """Phase 4 ships with this stubbed.  A Haiku tool_use call can be
    slotted in here when the rule path flags ambiguity.  Return ``None``
    to keep the rule-based verdict."""
    return None


# ── REDO-hint helper (used by the Orchestrator) ─────────────────────────────

def build_redo_hint(verdict: Verification) -> str:
    """Produce a short instruction the Orchestrator appends to the
    Responder's user message before retrying.

    Example::

        "The following numeric spans are not grounded in evidence:
         '25 %', '115 a'. Remove them or replace with exact values from
         the data_hits[] section."
    """
    if verdict.ungrounded_spans:
        spans = ", ".join(f"'{s}'" for s in verdict.ungrounded_spans[:6])
        return (
            f"Your previous answer contained ungrounded numeric spans: {spans}. "
            "Either remove them or replace them with exact values from the "
            "DATA_HITS section. Do not introduce new numbers."
        )
    if verdict.missing_safety_notes:
        return (
            "Your previous answer omitted or paraphrased a required safety "
            "callout. Quote the verbatim text from the DATA_HITS section."
        )
    return "Your previous answer was not accepted by the Verifier. Retry grounded in the DATA_HITS and CHUNKS only."
