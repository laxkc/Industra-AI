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

DEFAULT_MODEL = "claude-haiku-4-5"


# ── Client protocol ──────────────────────────────────────────────────────────

class _ClientLike(Protocol):
    def tool_call(
        self,
        system: str,
        user: str,
        tool: dict,
        *,
        model: str = DEFAULT_MODEL,
        max_tokens: int = 1024,
        temperature: float = 0.0,
    ) -> dict | None: ...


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
        model: str = DEFAULT_MODEL,
        max_tokens: int = 1024,
        temperature: float = 0.0,
    ) -> dict | None:
        import anthropic  # type: ignore
        self._ensure()

        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                response = self._client.messages.create(
                    model=model,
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
                return None
        else:
            logger.error("Claude rate-limited after 3 retries: %s", last_exc)
            return None

        # Extract the tool_input dict from the first tool_use block.
        for block in response.content:
            if getattr(block, "type", None) == "tool_use" and getattr(block, "name", "") == tool["name"]:
                raw = getattr(block, "input", None)
                return raw if isinstance(raw, dict) else None
        logger.warning("Claude did not return a tool_use block for tool=%s", tool["name"])
        return None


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
    model: str = DEFAULT_MODEL,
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
            model=model, max_tokens=max_tokens, temperature=temperature,
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.exception("LLM tool_call raised: %s", exc)
        return None
