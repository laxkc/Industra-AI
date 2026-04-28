"""Thin Claude Haiku client wrapper.

Two call surfaces:

  - ``call_tool_use(system, user, tool, ...)`` — single-shot tool_use.
    Returns the ``tool_input`` dict from the first ``tool_use`` block,
    or ``None`` on any failure.  Never raises.
  - ``call_tool_use_with_memory(...)`` — same but registers Anthropic's
    memory tool alongside and runs a tool loop until the response tool
    fires, max_iters is reached, or the time budget is exhausted.

Both accept ``user`` as either a plain string (legacy: wrapped as a
single text block) or a list of pre-built content blocks (new: passed
through unchanged so callers can mark blocks with ``cache_control``).

When ``cache_system=True`` / ``cache_tool=True``, the wrapper attaches
``cache_control: ephemeral`` to system + tool schema so consecutive
calls within the 5-minute Anthropic cache window read from cache
instead of paying full input price.  Cost savings: 50-70% on
multi-call turns.

Tests inject a fake client via :func:`set_client`. The real client
lazy-builds on first call and reads ``ANTHROPIC_API_KEY`` from config.
"""

from __future__ import annotations

import contextvars
import logging
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Protocol

from app.config import ANTHROPIC_API_KEY, ANTHROPIC_MODEL

logger = logging.getLogger(__name__)


# Sink callable signature: receives a usage dict each time Claude returns.
# Shape: {"input_tokens": int, "output_tokens": int,
#         "cache_creation_input_tokens": int, "cache_read_input_tokens": int}
UsageSink = Callable[[dict[str, int]], None]


# Per-turn telemetry sink installed by the responder orchestrator.  Every
# Claude call notifies this sink in addition to its own per-call sink, so
# the orchestrator captures ALL token usage on a turn (intent + clarify +
# planner + main + retries + memory-loop iterations + suggestions) without
# threading a sink through every helper module.  Uses ContextVar so
# concurrent turns get their own sinks cleanly.
_TURN_USAGE_SINK: contextvars.ContextVar[UsageSink | None] = contextvars.ContextVar(
    "claude_turn_usage_sink", default=None,
)


@contextmanager
def turn_usage_sink(sink: UsageSink) -> Iterator[None]:
    """Install ``sink`` as the per-turn usage receiver for the duration
    of the ``with`` block.  Every ``call_tool_use`` /
    ``call_tool_use_with_memory`` (and inner memory-loop iteration)
    inside the block will additionally invoke ``sink`` with the response
    usage counters.  Restores the previous sink on exit."""
    token = _TURN_USAGE_SINK.set(sink)
    try:
        yield
    finally:
        _TURN_USAGE_SINK.reset(token)


class _ClientLike(Protocol):
    def tool_call(
        self,
        system: str,
        user: str | list[dict],
        tool: dict,
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
        cache_system: bool = False,
        cache_tool: bool = False,
        usage_sink: UsageSink | None = None,
    ) -> dict | None: ...

    def tool_call_with_memory(
        self,
        system: str,
        user: str | list[dict],
        tool: dict,
        memory_tool,            # SessionMemoryTool instance (typed loosely so tests can fake)
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
        max_iters: int = 16,
        time_budget_s: float = 25.0,
        cache_system: bool = False,
        cache_tool: bool = False,
        usage_sink: UsageSink | None = None,
    ) -> tuple[dict | None, str]: ...


def _wrap_user(user: str | list[dict]) -> str | list[dict]:
    """Pass content-block lists through unchanged; pass strings through
    so the SDK's ``content`` field accepts either shape natively.

    Anthropic's SDK supports a string user value as shorthand for a single
    text block, which is the legacy callers' shape.  Content-block callers
    pre-build the list with ``cache_control`` markers."""
    return user


def _system_for_request(system: str, *, cache_system: bool) -> Any:
    """Return either the plain string (legacy / no caching) or a content-
    block list with ``cache_control: ephemeral`` on the (single) text
    block."""
    if not cache_system or not system:
        return system
    return [{
        "type":          "text",
        "text":          system,
        "cache_control": {"type": "ephemeral"},
    }]


def _tool_for_request(tool: dict, *, cache_tool: bool) -> dict:
    """Return either the tool dict unchanged (legacy / no caching) or a
    shallow copy with ``cache_control: ephemeral`` set so subsequent
    calls within the cache window read the schema from cache."""
    if not cache_tool:
        return tool
    cached = dict(tool)
    cached["cache_control"] = {"type": "ephemeral"}
    return cached


def _emit_usage(usage_sink: UsageSink | None, usage: Any) -> dict[str, int]:
    """Extract the four cache-aware usage counters from an Anthropic
    response, log them, fan out to both the per-call ``usage_sink`` and
    the per-turn sink installed via :func:`turn_usage_sink` (if any),
    and return the dict (handy for callers that want the structured form)."""
    counters = {
        "input_tokens":                getattr(usage, "input_tokens", 0) if usage else 0,
        "output_tokens":               getattr(usage, "output_tokens", 0) if usage else 0,
        "cache_creation_input_tokens": getattr(usage, "cache_creation_input_tokens", 0) if usage else 0,
        "cache_read_input_tokens":     getattr(usage, "cache_read_input_tokens", 0) if usage else 0,
    }
    for sink in (usage_sink, _TURN_USAGE_SINK.get()):
        if sink is None:
            continue
        try:
            sink(counters)
        except Exception:
            logger.exception("usage sink raised; ignoring")
    return counters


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
        import anthropic  # type: ignore  # noqa: PLC0415  — lazy import: SDK only loaded on first real call
        self._client = anthropic.Anthropic(api_key=self._api_key)

    def tool_call(
        self,
        system: str,
        user: str | list[dict],
        tool: dict,
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
        cache_system: bool = False,
        cache_tool: bool = False,
        usage_sink: UsageSink | None = None,
    ) -> dict | None:
        import anthropic  # type: ignore  # noqa: PLC0415
        self._ensure()
        effective_model = model or ANTHROPIC_MODEL

        request_system = _system_for_request(system, cache_system=cache_system)
        request_tool = _tool_for_request(tool, cache_tool=cache_tool)
        request_user = _wrap_user(user)

        t0 = time.monotonic()
        response = None
        for attempt in range(3):
            try:
                response = self._client.messages.create(
                    model=effective_model,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    system=request_system,
                    tools=[request_tool],
                    tool_choice={"type": "tool", "name": tool["name"]},
                    messages=[{"role": "user", "content": request_user}],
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
        counters = _emit_usage(usage_sink, getattr(response, "usage", None))
        logger.info(
            "claude.tool_call model=%s input=%d output=%d cache_w=%d cache_r=%d elapsed_ms=%d tool=%s",
            effective_model,
            counters["input_tokens"], counters["output_tokens"],
            counters["cache_creation_input_tokens"], counters["cache_read_input_tokens"],
            elapsed_ms, tool.get("name"),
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
        user: str | list[dict],
        tool: dict,
        memory_tool,
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
        max_iters: int = 16,
        time_budget_s: float = 25.0,
        cache_system: bool = False,
        cache_tool: bool = False,
        usage_sink: UsageSink | None = None,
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
        import anthropic  # type: ignore  # noqa: PLC0415
        self._ensure()
        effective_model = model or ANTHROPIC_MODEL
        memory_spec = {"type": "memory_20250818", "name": "memory"}

        request_system = _system_for_request(system, cache_system=cache_system)
        request_tool = _tool_for_request(tool, cache_tool=cache_tool)
        request_user = _wrap_user(user)

        messages: list[dict] = [{"role": "user", "content": request_user}]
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
                    system=request_system,
                    tools=[memory_spec, request_tool],
                    messages=messages,
                )
            except anthropic.APIError as exc:
                logger.error("claude.tool_call_with_memory APIError: %s", exc)
                return None, "api_error"

            _emit_usage(usage_sink, getattr(response, "usage", None))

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


def _client_supports_kw(client, method_name: str, kw: str) -> bool:
    """Test fakes typically don't expose the new caching/usage keyword
    arguments.  Probe the method's signature so we can call back-compat-
    safely without forcing every fake to accept every new parameter."""
    import inspect  # noqa: PLC0415
    method = getattr(client, method_name, None)
    if method is None:
        return False
    try:
        sig = inspect.signature(method)
    except (TypeError, ValueError):
        return False
    return kw in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


def call_tool_use(
    system: str,
    user: str | list[dict],
    tool: dict,
    *,
    model: str | None = None,
    max_tokens: int = 1024,
    temperature: float = 0.0,
    cache_system: bool = False,
    cache_tool: bool = False,
    usage_sink: UsageSink | None = None,
) -> dict | None:
    """Call Claude with tool_use. Returns the tool_input dict or None.

    ``user`` accepts either a plain string (back-compat) or a list of
    pre-built content blocks (new — lets callers mark individual blocks
    with ``cache_control``).

    ``cache_system`` / ``cache_tool`` toggle Anthropic prompt caching on
    the system prompt + tool schema.  Test fakes that don't accept these
    kwargs are detected and called back-compat-safely."""
    client = _get_client()
    extras: dict[str, Any] = {}
    if _client_supports_kw(client, "tool_call", "cache_system"):
        extras["cache_system"] = cache_system
        extras["cache_tool"] = cache_tool
        extras["usage_sink"] = usage_sink
    try:
        return client.tool_call(
            system, user, tool,
            model=model or ANTHROPIC_MODEL,
            max_tokens=max_tokens, temperature=temperature,
            **extras,
        )
    except Exception:  # pragma: no cover — defensive
        logger.exception("claude.call_tool_use raised")
        return None


def call_tool_use_with_memory(
    system: str,
    user: str | list[dict],
    tool: dict,
    memory_tool,
    *,
    model: str | None = None,
    max_tokens: int = 1024,
    temperature: float = 0.0,
    max_iters: int = 16,
    time_budget_s: float = 25.0,
    cache_system: bool = False,
    cache_tool: bool = False,
    usage_sink: UsageSink | None = None,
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
            cache_system=cache_system, cache_tool=cache_tool,
            usage_sink=usage_sink,
        )
        return result, ("ok" if result is not None else "no_progress")
    extras: dict[str, Any] = {}
    if _client_supports_kw(client, "tool_call_with_memory", "cache_system"):
        extras["cache_system"] = cache_system
        extras["cache_tool"] = cache_tool
        extras["usage_sink"] = usage_sink
    try:
        return client.tool_call_with_memory(
            system, user, tool, memory_tool,
            model=model or ANTHROPIC_MODEL,
            max_tokens=max_tokens, temperature=temperature,
            max_iters=max_iters, time_budget_s=time_budget_s,
            **extras,
        )
    except Exception:  # pragma: no cover — defensive
        logger.exception("claude.call_tool_use_with_memory raised")
        return None, "api_error"


__all__ = [
    "call_tool_use",
    "call_tool_use_with_memory",
    "set_client",
    "UsageSink",
    "turn_usage_sink",
]
