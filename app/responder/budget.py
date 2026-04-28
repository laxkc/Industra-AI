"""Phase D — pre-call token-budget enforcement.

Runs as the first step inside ``_call_responder_with_retries``.  Estimates
the total input-token footprint of the upcoming Claude call (system +
tool schema + EVIDENCE + PRIOR_TURNS + QUESTION); when it exceeds
``PER_TURN_INPUT_TOKEN_CAP``, trims in priority order:

  1. PRIOR_TURNS (least valuable for grounding) → drop oldest first
  2. EVIDENCE (drop lowest-score chunks) → never below ``MIN_EVIDENCE_AFTER_TRIM``

The trim is purely a backstop — Phase C's relevance-gated packer should
keep evidence small enough that this rarely fires.  When it does, the
log line carries ``trim_reason`` so ops can spot patterns.

Token counting uses the cheap ``len(text) // 4`` heuristic — accurate
to within ~10% for the manual's text mix.  Anthropic-precise counting
would require their tokenizer endpoint, overkill for a pre-flight
check whose cap has 30%+ headroom.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from app import config as _cfg


logger = logging.getLogger(__name__)


# Cheap heuristic: ~4 chars per English token.  Within ±10% of Anthropic's
# tokenizer for prose; sufficient for a budget guardrail with headroom.
_CHARS_PER_TOKEN = 4


@dataclass
class BudgetReport:
    """Returned by :func:`enforce_budget` so callers can surface the
    trim decision in telemetry / SSE events."""
    estimated_tokens:    int
    cap:                 int
    trimmed_history:     bool
    trimmed_evidence:    bool
    trim_reason:         str   # "" when no trim; "history" / "evidence" / "history+evidence"
    history_after_trim:  list[dict[str, str]] | None
    evidence_after_trim: str   # the (possibly-trimmed) EVIDENCE block text


def _count_tokens(text: str) -> int:
    """Cheap heuristic — ``len(text) // _CHARS_PER_TOKEN``.  Within
    ~10% of Anthropic's tokenizer for English prose."""
    if not text:
        return 0
    return max(1, len(text) // _CHARS_PER_TOKEN)


def _estimate_payload_tokens(
    system_prompt:  str,
    tool_schema:    dict,
    evidence_block: str,
    history:        list[dict[str, str]] | None,
    question:       str,
) -> int:
    """Add up the heuristic token count for everything bound for Claude."""
    tokens = (
        _count_tokens(system_prompt)
        + _count_tokens(json.dumps(tool_schema, default=str))
        + _count_tokens(evidence_block)
        + _count_tokens(question)
    )
    if history:
        for h in history[-4:]:
            tokens += _count_tokens(h.get("question", ""))
            tokens += _count_tokens(h.get("answer", ""))
    return tokens


def _trim_history_oldest_first(
    history: list[dict[str, str]] | None,
) -> list[dict[str, str]] | None:
    """Drop the oldest history turn.  Returns ``None`` when history is
    already empty so caller doesn't keep trimming a non-existent list."""
    if not history:
        return None
    if len(history) <= 1:
        return []
    return history[1:]


def _trim_evidence_lowest_score(
    evidence_block: str,
    target_chars:   int,
) -> str:
    """Drop chunks from the END of the evidence block (those have the
    lowest RRF score per packer ordering) until the block fits under
    ``target_chars``.  Each chunk is delimited by a blank line.

    Returns the trimmed block.  Never returns empty — keeps at least
    the first chunk so the prompt has SOMETHING to ground on."""
    if len(evidence_block) <= target_chars:
        return evidence_block
    chunks = evidence_block.split("\n\n")
    if not chunks:
        return evidence_block
    while len(chunks) > 1 and len("\n\n".join(chunks)) > target_chars:
        chunks.pop()
    return "\n\n".join(chunks)


def enforce_budget(
    *,
    system_prompt:  str,
    tool_schema:    dict,
    evidence_block: str,
    history:        list[dict[str, str]] | None,
    question:       str,
) -> BudgetReport:
    """Run the budget check + trim ladder.  Returns a :class:`BudgetReport`
    so the caller can swap in the trimmed history / evidence and emit
    telemetry."""
    cap = int(_cfg.PER_TURN_INPUT_TOKEN_CAP)
    estimated = _estimate_payload_tokens(
        system_prompt, tool_schema, evidence_block, history, question,
    )

    if estimated <= cap:
        return BudgetReport(
            estimated_tokens=estimated, cap=cap,
            trimmed_history=False, trimmed_evidence=False,
            trim_reason="",
            history_after_trim=history, evidence_after_trim=evidence_block,
        )

    # Step 1 — drop history aggressively.  Each iteration drops one turn.
    trimmed_history = False
    cur_history = history
    while cur_history and estimated > cap:
        cur_history = _trim_history_oldest_first(cur_history)
        trimmed_history = True
        estimated = _estimate_payload_tokens(
            system_prompt, tool_schema, evidence_block, cur_history, question,
        )

    if estimated <= cap:
        logger.warning(
            "budget_trim: history trimmed (estimated=%d, cap=%d)",
            estimated, cap,
        )
        return BudgetReport(
            estimated_tokens=estimated, cap=cap,
            trimmed_history=True, trimmed_evidence=False,
            trim_reason="history",
            history_after_trim=cur_history, evidence_after_trim=evidence_block,
        )

    # Step 2 — trim evidence by dropping low-score chunks.  Compute target
    # chars based on remaining budget after fixed costs.
    fixed_tokens = (
        _count_tokens(system_prompt)
        + _count_tokens(json.dumps(tool_schema, default=str))
        + _count_tokens(question)
    )
    if cur_history:
        for h in cur_history:
            fixed_tokens += _count_tokens(h.get("question", ""))
            fixed_tokens += _count_tokens(h.get("answer", ""))
    evidence_token_budget = cap - fixed_tokens
    min_evidence = int(_cfg.MIN_EVIDENCE_AFTER_TRIM)
    target_evidence_tokens = max(min_evidence, evidence_token_budget)
    target_evidence_chars = target_evidence_tokens * _CHARS_PER_TOKEN

    cur_evidence = _trim_evidence_lowest_score(evidence_block, target_evidence_chars)
    estimated = _estimate_payload_tokens(
        system_prompt, tool_schema, cur_evidence, cur_history, question,
    )
    trim_reason = "history+evidence" if trimmed_history else "evidence"
    logger.warning(
        "budget_trim: evidence trimmed (final estimated=%d, cap=%d, reason=%s)",
        estimated, cap, trim_reason,
    )
    return BudgetReport(
        estimated_tokens=estimated, cap=cap,
        trimmed_history=trimmed_history, trimmed_evidence=True,
        trim_reason=trim_reason,
        history_after_trim=cur_history, evidence_after_trim=cur_evidence,
    )


def estimate_input_tokens_for_plan_event(
    system_prompt:  str,
    tool_schema:    dict,
    evidence_block: str,
    history:        list[dict[str, str]] | None,
    question:       str,
) -> int:
    """Public helper for the ``plan`` SSE event payload — same heuristic
    estimate, exposed for telemetry without forcing the caller to also
    run the trim ladder."""
    return _estimate_payload_tokens(
        system_prompt, tool_schema, evidence_block, history, question,
    )
