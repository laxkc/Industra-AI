"""Thin Claude Haiku client wrapper.

Single call surface — ``call_tool_use(system, user, tool)`` — returns
the ``tool_input`` dict from the first ``tool_use`` block, or ``None``
on any failure. Never raises.

Tests inject a fake client via :func:`set_client`. The real client
lazy-builds on first call and reads ``ANTHROPIC_API_KEY`` from config.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Protocol

from app.config import ANTHROPIC_API_KEY, ANTHROPIC_MODEL

logger = logging.getLogger(__name__)


# ── Client protocol ─────────────────────────────────────────────────────────

class _ClientLike(Protocol):
    def tool_call(
        self,
        system: str,
        user: str,
        tool: dict,
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
    ) -> dict | None: ...

    def tool_call_with_memory(
        self,
        system: str,
        user: str,
        tool: dict,
        memory_tool,            # SessionMemoryTool instance (typed loosely so tests can fake)
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
        max_iters: int = 16,
        time_budget_s: float = 25.0,
    ) -> tuple[dict | None, str]: ...


# ── Real Anthropic-backed client ────────────────────────────────────────────

class _AnthropicClient:
    def __init__(self, api_key: str) -> None:
        if not api_key:
            raise RuntimeError(
                "ANTHROPIC_API_KEY is required to call Claude. Set it in .env."
            )
        self._api_key = api_key
        self._client = None  # lazy

    def _ensure(self) -> None:
        if self._client is not None:
            return
        import anthropic  # type: ignore
        self._client = anthropic.Anthropic(api_key=self._api_key)

    def tool_call(
        self,
        system: str,
        user: str,
        tool: dict,
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
    ) -> dict | None:
        import anthropic  # type: ignore
        self._ensure()
        effective_model = model or ANTHROPIC_MODEL

        t0 = time.monotonic()
        response = None
        for attempt in range(3):
            try:
                response = self._client.messages.create(
                    model=effective_model,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    system=system,
                    tools=[tool],
                    tool_choice={"type": "tool", "name": tool["name"]},
                    messages=[{"role": "user", "content": user}],
                )
                break
            except anthropic.RateLimitError:
                wait = 2 ** (attempt + 1)
                logger.warning("Claude rate limit, sleeping %ds", wait)
                time.sleep(wait)
            except anthropic.APIError as exc:
                logger.error("Claude API error: %s", exc)
                return None
        if response is None:
            return None

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        usage = getattr(response, "usage", None)
        logger.info(
            "claude.tool_call model=%s input=%d output=%d elapsed_ms=%d tool=%s",
            effective_model,
            getattr(usage, "input_tokens", 0) if usage else 0,
            getattr(usage, "output_tokens", 0) if usage else 0,
            elapsed_ms,
            tool.get("name"),
        )

        for block in getattr(response, "content", []) or []:
            if (
                getattr(block, "type", None) == "tool_use"
                and getattr(block, "name", "") == tool["name"]
            ):
                raw = getattr(block, "input", None)
                if isinstance(raw, dict):
                    return raw
                break
        return None

    def tool_call_with_memory(
        self,
        system: str,
        user: str,
        tool: dict,
        memory_tool,
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
        max_iters: int = 16,
        time_budget_s: float = 25.0,
    ) -> tuple[dict | None, str]:
        """Tool-loop variant that registers the Anthropic memory tool
        alongside the response tool.  Returns ``(result, reason)`` where
        ``reason`` is one of:

          - ``"ok"`` — response tool emitted; ``result`` is the dict
          - ``"max_iters"`` — loop hit ``max_iters`` cap
          - ``"timeout"`` — wall-clock ``time_budget_s`` exceeded
          - ``"api_error"`` — Anthropic SDK raised
          - ``"no_progress"`` — Claude returned text without any tool_use
            on the FIRST iteration (too early to be a final answer)
          - ``"text_only_final"`` — Claude returned text without any
            tool_use on iter ≥ 1; the text is wrapped as a synthetic
            ``submit_response`` and returned to the caller. This captures
            the common case where the model finishes memory exploration
            and writes its answer as prose instead of invoking the
            response tool.

        Caller (the responder) inspects the reason to decide whether
        to fall back to a no-memory retry (Layer 2) or surface the
        failure to the user."""
        import anthropic  # type: ignore
        self._ensure()
        effective_model = model or ANTHROPIC_MODEL
        memory_spec = {"type": "memory_20250818", "name": "memory"}
        messages: list[dict] = [{"role": "user", "content": user}]
        t_start = time.monotonic()

        for iter_idx in range(max_iters):
            elapsed = time.monotonic() - t_start
            if elapsed > time_budget_s:
                logger.warning(
                    "tool_call_with_memory: time budget exhausted after "
                    "%.1fs (iter=%d)", elapsed, iter_idx,
                )
                return None, "timeout"

            try:
                response = self._client.beta.messages.create(
                    model=effective_model,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    system=system,
                    tools=[memory_spec, tool],
                    messages=messages,
                )
            except anthropic.APIError as exc:
                logger.error("claude.tool_call_with_memory APIError: %s", exc)
                return None, "api_error"

            blocks = list(getattr(response, "content", []) or [])
            # Did Claude emit the response tool this round?  If so, we're done.
            for b in blocks:
                if (
                    getattr(b, "type", None) == "tool_use"
                    and getattr(b, "name", "") == tool["name"]
                ):
                    raw = getattr(b, "input", None)
                    if isinstance(raw, dict):
                        logger.info(
                            "tool_call_with_memory: ok (iters=%d, elapsed=%.1fs)",
                            iter_idx + 1, time.monotonic() - t_start,
                        )
                        return raw, "ok"

            # Otherwise, dispatch any memory tool_use blocks and loop.
            assistant_content = []
            tool_results = []
            saw_memory_call = False
            for b in blocks:
                if getattr(b, "type", None) == "tool_use" and getattr(b, "name", "") == "memory":
                    assistant_content.append(b)
                    result = memory_tool.call(getattr(b, "input", {}))
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": getattr(b, "id", ""),
                        "content": str(result),
                    })
                    saw_memory_call = True
                else:
                    assistant_content.append(b)
            if not saw_memory_call:
                # On iter ≥ 1, Claude has already explored memory and is
                # writing its answer as prose. Wrap that prose as a
                # synthetic ``submit_response`` so the responder treats
                # it as Layer 1's answer instead of discarding it and
                # falling through to Layer 2 (which then pays an extra
                # API call, often with 429 risk).  Iter 0 stays on the
                # old ``no_progress`` path — it's too early for prose
                # to be a legitimate final answer.
                if iter_idx >= 1:
                    text = "\n".join(
                        (getattr(b, "text", "") or "")
                        for b in blocks
                        if getattr(b, "type", None) == "text"
                    ).strip()
                    if text:
                        logger.info(
                            "tool_call_with_memory: text-only final (iter=%d, chars=%d)",
                            iter_idx, len(text),
                        )
                        return {
                            "answer_text":      text,
                            "artifact_type":    "text",
                            "artifact_payload": None,
                            "citations":        [],
                            "confidence_band":  "low",
                            "safety_notes":     [],
                        }, "text_only_final"
                logger.warning(
                    "tool_call_with_memory: no memory call + no response tool, "
                    "ending (iter=%d)", iter_idx,
                )
                return None, "no_progress"
            messages.append({"role": "assistant", "content": assistant_content})
            messages.append({"role": "user", "content": tool_results})

        logger.warning("tool_call_with_memory: hit max_iters=%d", max_iters)
        return None, "max_iters"


# ── Module-level client switch ──────────────────────────────────────────────

_client: _ClientLike | None = None
_client_lock = threading.Lock()


def set_client(client: _ClientLike | None) -> None:
    """Install a custom client. Passing ``None`` re-enables the real one."""
    global _client
    with _client_lock:
        _client = client


def _get_client() -> _ClientLike:
    global _client
    if _client is not None:
        return _client
    with _client_lock:
        if _client is None:
            _client = _AnthropicClient(ANTHROPIC_API_KEY)
    return _client


# ── Public helper ────────────────────────────────────────────────────────────

def call_tool_use(
    system: str,
    user: str,
    tool: dict,
    *,
    model: str | None = None,
    max_tokens: int = 1024,
    temperature: float = 0.0,
) -> dict | None:
    """Call Claude with tool_use. Returns the tool_input dict or None."""
    try:
        return _get_client().tool_call(
            system, user, tool,
            model=model or ANTHROPIC_MODEL,
            max_tokens=max_tokens, temperature=temperature,
        )
    except Exception:  # pragma: no cover — defensive
        logger.exception("claude.call_tool_use raised")
        return None


def call_tool_use_with_memory(
    system: str,
    user: str,
    tool: dict,
    memory_tool,
    *,
    model: str | None = None,
    max_tokens: int = 1024,
    temperature: float = 0.0,
    max_iters: int = 16,
    time_budget_s: float = 25.0,
) -> tuple[dict | None, str]:
    """Tool-loop wrapper — returns ``(result, reason)`` per the docstring
    on ``_AnthropicClient.tool_call_with_memory``.  When the underlying
    client doesn't implement the loop variant (test fakes), we fall
    back to the single-shot path and synthesize a reason of ``"ok"``
    for any non-None result so callers don't need to special-case
    test environments."""
    client = _get_client()
    if not hasattr(client, "tool_call_with_memory"):
        result = call_tool_use(
            system, user, tool,
            model=model, max_tokens=max_tokens, temperature=temperature,
        )
        return result, ("ok" if result is not None else "no_progress")
    try:
        return client.tool_call_with_memory(
            system, user, tool, memory_tool,
            model=model or ANTHROPIC_MODEL,
            max_tokens=max_tokens, temperature=temperature,
            max_iters=max_iters, time_budget_s=time_budget_s,
        )
    except Exception:  # pragma: no cover — defensive
        logger.exception("claude.call_tool_use_with_memory raised")
        return None, "api_error"


__all__ = ["call_tool_use", "call_tool_use_with_memory", "set_client"]
