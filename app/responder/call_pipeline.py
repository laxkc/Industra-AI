"""The Claude responder-call pipeline: Layer 1 (memory or plain) →
primary retry → Layer 2 (no-memory fallback) → diagram widen-retry.

Bundled into a single function so ``answer_turn`` can issue one named
call instead of carrying nested closures + ``nonlocal`` state.

Threads cache flags + a usage sink through every Claude call so cost
telemetry (Phase E) can aggregate token counts across the whole turn.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from app import claude, config as _cfg


logger = logging.getLogger(__name__)


@dataclass
class CallResult:
    """All state the orchestrator needs from the call pipeline.

    ``tool_input`` is the chosen Claude response (None if every attempt
    came back unusable).  ``layer_used`` is ``"primary"`` or ``"no_memory"``
    — the Layer-3 template path is set by the orchestrator after this
    function returns ``tool_input=None``.  ``memory_loop_reason`` is the
    string the memory loop returned when it gave up; surfaces in the
    Layer-2 warning log.

    ``usage`` accumulates token + cache counters across every Claude call
    issued during the turn (primary + retries + memory-loop iterations
    + widen-retry).  Used by the orchestrator to populate
    ``TurnResult.cost_metrics``.  ``call_count`` is the number of actual
    API calls made (each memory-loop iteration counts)."""
    tool_input:         dict | None
    layer_used:         str
    memory_loop_reason: str | None
    usage:              dict[str, int] = field(default_factory=lambda: {
        "input_tokens": 0, "output_tokens": 0,
        "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
    })
    call_count:         int = 0


def _call_responder_with_retries(
    *,
    intent:                   str,
    system_prompt:            str,
    system_prompt_for_memory: str,
    user_message:             str | list[dict],
    responder_tool:           dict,
    memory_tool,
    skill_token_cap:          int,
) -> CallResult:
    """Drive the full retry ladder for a single turn.

    Total Claude calls per turn: ≤ 2 for non-diagram, ≤ 3 for diagram.
    The two retry layers are mutually exclusive — primary-retry handles
    "first call returned nothing", widen-retry handles "diagram dropped
    artifact_payload"; only one fires per call attempt."""
    layer_used = "primary"
    memory_loop_reason: str | None = None
    usage_total: dict[str, int] = {
        "input_tokens": 0, "output_tokens": 0,
        "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
    }
    call_count = 0

    def _on_usage(counters: dict[str, int]) -> None:
        nonlocal call_count
        for k, v in counters.items():
            usage_total[k] = usage_total.get(k, 0) + int(v)
        call_count += 1

    cache_kwargs: dict[str, Any] = {
        "cache_system": _cfg.PROMPT_CACHE_ENABLED,
        "cache_tool":   _cfg.PROMPT_CACHE_ENABLED,
        "usage_sink":   _on_usage,
    }

    def _call_primary(max_tokens: int) -> dict | None:
        nonlocal memory_loop_reason
        if memory_tool is not None:
            res, reason = claude.call_tool_use_with_memory(
                system=system_prompt_for_memory,
                user=user_message,
                tool=responder_tool,
                memory_tool=memory_tool,
                max_tokens=max_tokens,
                temperature=0.0,
                **cache_kwargs,
            )
            memory_loop_reason = reason
            return res
        return claude.call_tool_use(
            system=system_prompt,
            user=user_message,
            tool=responder_tool,
            max_tokens=max_tokens,
            temperature=0.0,
            **cache_kwargs,
        )

    def _call_no_memory(max_tokens: int) -> dict | None:
        return claude.call_tool_use(
            system=system_prompt,
            user=user_message,
            tool=responder_tool,
            max_tokens=max_tokens,
            temperature=0.0,
            **cache_kwargs,
        )

    def _is_usable(ti) -> bool:
        return isinstance(ti, dict) and bool(ti)

    tool_input = _call_primary(skill_token_cap)
    if not _is_usable(tool_input):
        logger.info("primary LLM call returned empty; retrying once")
        tool_input = _call_primary(skill_token_cap)

    if not _is_usable(tool_input) and memory_tool is not None:
        logger.warning(
            "Layer 2: memory-loop exhausted (reason=%s); retrying without memory",
            memory_loop_reason or "unknown",
        )
        tool_input = _call_no_memory(skill_token_cap)
        if _is_usable(tool_input):
            layer_used = "no_memory"
            logger.info("Layer 2 succeeded — answer served without memory access")

    # Diagram widen-retry: only fires when ``artifact_payload`` came back
    # as None (Haiku's tell for "I hit max_tokens and dropped the field
    # rather than truncate the SVG").  Doubles the budget, capped at 8000.
    if (
        intent == "diagram"
        and isinstance(tool_input, dict)
        and tool_input.get("artifact_payload") is None
    ):
        widened = min(max(skill_token_cap * 2, 4000), 8000)
        logger.info(
            "diagram responder dropped artifact_payload — widening to %d tokens",
            widened,
        )
        retry = _call_primary(widened)
        if isinstance(retry, dict) and retry.get("artifact_payload") is not None:
            tool_input = retry

    return CallResult(
        tool_input=tool_input,
        layer_used=layer_used,
        memory_loop_reason=memory_loop_reason,
        usage=usage_total,
        call_count=call_count,
    )
