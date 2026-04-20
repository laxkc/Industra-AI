"""
Pluggable Claude client wrapper for the Phase-3 agents.

Why this exists
---------------
Both the Planner and the Responder call Claude Haiku with ``tool_use``
to enforce structured JSON output.  We deliberately route every LLM
call through a single small interface so:

  * Tests can inject a ``FakeClient`` that returns canned JSON without
    the ``anthropic`` SDK being installed.
  * Retry + rate-limit handling lives in one place.
  * When we migrate to a different provider (or to a local model), only
    this file changes.

Interface
---------

Callers invoke :func:`call_tool_use` with:

    system   : str
    user     : str
    tool     : dict                        # anthropic tool schema
    model    : str   = default haiku
    max_tokens : int = 1024
    temperature : float = 0.0

It returns the ``tool_input`` dict from the first ``tool_use`` block,
or ``None`` if Claude declined / failed / returned invalid output.
Never raises.

For unit tests, call :func:`set_client` to inject a custom object with a
``.tool_call(system, user, tool, **kw) -> dict | None`` method.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Protocol

logger = logging.getLogger(__name__)


# ── Constants ────────────────────────────────────────────────────────────────
# Model id is no longer a module-level literal — read lazily from
# ``app.config.ANTHROPIC_MODEL`` so deploys can pin a specific dated
# variant via env without patching source. ``_default_model()`` is the
# single lookup helper used by every public signature in this file.


def _default_model() -> str:
    from app.config import ANTHROPIC_MODEL  # noqa: PLC0415
    return ANTHROPIC_MODEL


# Phase R-2: `tool_call` needs to distinguish "no tool_use block because
# the LLM truncated at max_tokens" from "no tool_use block because the
# LLM refused / errored".  The caller (responder) uses the tag to widen
# the budget and retry before falling back.
TOOL_CALL_OK         = "ok"
TOOL_CALL_TRUNCATED  = "max_tokens"
TOOL_CALL_NO_TOOLUSE = "no_tool_use"
TOOL_CALL_ERROR      = "api_error"


class ToolCallResult:
    """Structured outcome of a single tool_call round-trip.

    The legacy callers that stored the returned dict continue to work:
    ``if not result: fallback`` is falsy when ``tool_input is None``.
    New callers reach for ``result.reason`` to branch on truncation.
    """

    __slots__ = ("tool_input", "reason", "stop_reason", "usage", "elapsed_ms")

    def __init__(
        self,
        tool_input: dict | None,
        reason: str,
        stop_reason: str | None = None,
        usage: dict | None = None,
        elapsed_ms: int = 0,
    ) -> None:
        self.tool_input = tool_input
        self.reason = reason
        self.stop_reason = stop_reason
        self.usage = usage or {}
        self.elapsed_ms = elapsed_ms

    # Truthy when the call succeeded AND parsed.
    def __bool__(self) -> bool:
        return self.tool_input is not None and self.reason == TOOL_CALL_OK

    @property
    def truncated(self) -> bool:
        return self.reason == TOOL_CALL_TRUNCATED


# ── Client protocol ──────────────────────────────────────────────────────────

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

    def tool_call_detailed(
        self,
        system: str,
        user: str,
        tool: dict,
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
    ) -> "ToolCallResult": ...

    # Phase Y-9 — multi-tool auto-choice for the reasoner's memory-loop.
    # Clients that don't implement this stay limited to one-shot
    # ``tool_call`` (the legacy path).  Implementations accept a
    # pre-built message history (list of ``{role, content}`` dicts in
    # Anthropic's shape) + a list of tools; return a ``MessagesResult``
    # carrying the raw content blocks + stop reason so callers can
    # dispatch tool_use blocks themselves.
    def messages_call(
        self,
        system: str,
        messages: list[dict],
        tools: list[dict],
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
    ) -> "MessagesResult": ...


class MessagesResult:
    """Phase Y-9 — result of a multi-tool auto-choice call.

    ``content_blocks`` mirrors Anthropic's response shape: each block
    is either ``{"type": "text", "text": str}`` or
    ``{"type": "tool_use", "id": str, "name": str, "input": dict}``.
    The caller dispatches tool_use blocks and appends a tool_result
    user message for the next loop iteration.
    """

    __slots__ = ("content_blocks", "stop_reason", "usage", "elapsed_ms", "ok")

    def __init__(
        self,
        content_blocks: list[dict],
        stop_reason: str | None = None,
        usage: dict | None = None,
        elapsed_ms: int = 0,
        ok: bool = True,
    ) -> None:
        self.content_blocks = content_blocks
        self.stop_reason = stop_reason
        self.usage = usage or {}
        self.elapsed_ms = elapsed_ms
        self.ok = ok

    def __bool__(self) -> bool:
        return self.ok


# ── Anthropic-backed implementation (lazy) ──────────────────────────────────

class _AnthropicClient:
    """Production client.  Imports ``anthropic`` lazily so pure-Python tests
    can import this module without the SDK installed."""

    def __init__(self, api_key: str):
        self._api_key = api_key
        self._client: Any = None
        self._lock = threading.Lock()

    def _ensure(self):
        if self._client is None:
            with self._lock:
                if self._client is None:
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
        """Back-compat wrapper. Returns the tool_input dict on success,
        ``None`` on any failure (matches the pre-Phase-R contract)."""
        result = self.tool_call_detailed(
            system=system, user=user, tool=tool,
            model=model, max_tokens=max_tokens, temperature=temperature,
        )
        return result.tool_input if result.reason == TOOL_CALL_OK else None

    def tool_call_detailed(
        self,
        system: str,
        user: str,
        tool: dict,
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
    ) -> ToolCallResult:
        """Issue one tool_call and return a structured outcome.

        Observes ``response.stop_reason`` and ``response.usage`` so the
        caller can distinguish a `max_tokens` truncation (retryable with
        a widened budget) from a genuine error or refusal (fall back).
        Emits one INFO log line per successful HTTP round-trip with the
        full usage profile — feeds the §14.2 structured-log contract.
        """
        import anthropic  # type: ignore
        self._ensure()
        effective_model = model or _default_model()

        t0 = time.monotonic()
        last_exc: Exception | None = None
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
            except anthropic.RateLimitError as exc:
                wait = 2 ** (attempt + 1)
                logger.warning("Claude rate limit on attempt %d — sleeping %ds", attempt + 1, wait)
                time.sleep(wait)
                last_exc = exc
            except anthropic.APIError as exc:
                logger.error("Claude API error: %s", exc)
                return ToolCallResult(
                    None, TOOL_CALL_ERROR,
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                )
        else:
            logger.error("Claude rate-limited after 3 retries: %s", last_exc)
            return ToolCallResult(
                None, TOOL_CALL_ERROR,
                elapsed_ms=int((time.monotonic() - t0) * 1000),
            )

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        stop_reason = getattr(response, "stop_reason", None)
        usage_obj = getattr(response, "usage", None)
        usage = {
            "input_tokens":  getattr(usage_obj, "input_tokens", 0) if usage_obj else 0,
            "output_tokens": getattr(usage_obj, "output_tokens", 0) if usage_obj else 0,
        }
        # Single structured line per round-trip — feeds the observability
        # contract in docs/backend-testing-plan.md §14.2.
        logger.info(
            "llm.tool_call stop_reason=%s model=%s input=%d output=%d max_tokens=%d elapsed_ms=%d tool=%s",
            stop_reason, effective_model, usage["input_tokens"], usage["output_tokens"],
            max_tokens, elapsed_ms, tool.get("name"),
        )

        # Extract the tool_input dict from the first tool_use block.
        for block in getattr(response, "content", []) or []:
            if (
                getattr(block, "type", None) == "tool_use"
                and getattr(block, "name", "") == tool["name"]
            ):
                raw = getattr(block, "input", None)
                if isinstance(raw, dict):
                    return ToolCallResult(
                        raw, TOOL_CALL_OK,
                        stop_reason=stop_reason, usage=usage, elapsed_ms=elapsed_ms,
                    )
                # Malformed input — treat as a non-tool_use outcome so
                # the caller can decide whether to retry.
                break

        # No usable tool_use block.  Distinguish truncation from refusal
        # so the responder's retry path can widen the budget only when
        # doing so is likely to help.
        if stop_reason == "max_tokens":
            logger.warning(
                "Claude truncated at max_tokens without completing tool_use for tool=%s (max_tokens=%d)",
                tool.get("name"), max_tokens,
            )
            return ToolCallResult(
                None, TOOL_CALL_TRUNCATED,
                stop_reason=stop_reason, usage=usage, elapsed_ms=elapsed_ms,
            )
        logger.warning("Claude did not return a tool_use block for tool=%s (stop_reason=%s)",
                       tool.get("name"), stop_reason)
        return ToolCallResult(
            None, TOOL_CALL_NO_TOOLUSE,
            stop_reason=stop_reason, usage=usage, elapsed_ms=elapsed_ms,
        )


# ── Module-level client switch ──────────────────────────────────────────────

_client: _ClientLike | None = None
_client_lock = threading.Lock()


def set_client(client: _ClientLike | None) -> None:
    """Install a custom client.  Passing ``None`` re-enables the real one."""
    global _client
    with _client_lock:
        _client = client


def _get_client() -> _ClientLike:
    global _client
    if _client is not None:
        return _client
    # Lazy-build the real Anthropic client.
    from app.config import ANTHROPIC_API_KEY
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
    """
    Invoke the active client's ``tool_call`` and return the tool_input dict.
    Never raises — returns ``None`` on any failure so callers can fall back.
    """
    try:
        return _get_client().tool_call(
            system, user, tool,
            model=model or _default_model(),
            max_tokens=max_tokens, temperature=temperature,
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.exception("LLM tool_call raised: %s", exc)
        return None


def call_messages(
    system: str,
    messages: list[dict],
    tools: list[dict],
    *,
    model: str | None = None,
    max_tokens: int = 1024,
    temperature: float = 0.0,
) -> MessagesResult:
    """Phase Y-9 — multi-tool auto-choice call.

    Returns an ``ok=False`` result (never raises) when the backing
    client doesn't implement ``messages_call`` — callers fall back
    to one-shot ``tool_call`` on that signal.
    """
    try:
        client = _get_client()
        fn = getattr(client, "messages_call", None)
        if not callable(fn):
            return MessagesResult(content_blocks=[], ok=False)
        return fn(
            system, messages, tools,
            model=model or _default_model(),
            max_tokens=max_tokens, temperature=temperature,
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.exception("LLM messages_call raised: %s", exc)
        return MessagesResult(content_blocks=[], ok=False)


def call_tool_use_detailed(
    system: str,
    user: str,
    tool: dict,
    *,
    model: str | None = None,
    max_tokens: int = 1024,
    temperature: float = 0.0,
) -> ToolCallResult:
    """Structured-outcome variant.  Callers that need to distinguish
    truncation from error (responder's widen-on-truncation retry) use
    this; legacy callers stay on ``call_tool_use``."""
    try:
        client = _get_client()
        # Optional API — stubs that only implement ``tool_call`` still work.
        fn = getattr(client, "tool_call_detailed", None)
        if callable(fn):
            return fn(
                system, user, tool,
                model=model or _default_model(),
                max_tokens=max_tokens, temperature=temperature,
            )
        legacy = client.tool_call(
            system, user, tool,
            model=model or _default_model(),
            max_tokens=max_tokens, temperature=temperature,
        )
        reason = TOOL_CALL_OK if isinstance(legacy, dict) else TOOL_CALL_NO_TOOLUSE
        return ToolCallResult(legacy if isinstance(legacy, dict) else None, reason)
    except Exception as exc:  # pragma: no cover — defensive
        logger.exception("LLM tool_call raised: %s", exc)
        return None
