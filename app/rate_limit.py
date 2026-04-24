"""Shared 429 circuit breaker for concurrent Anthropic calls.

When one worker sees a ``RateLimitError``, tripping the breaker causes
every other worker to pause before its next request. Without this,
each worker independently burns the SDK's retry budget against the
same empty token bucket — a thundering herd that drains headroom even
after the bucket starts refilling.

Usage (call site)::

    from app import rate_limit

    rate_limit.wait_if_paused()          # before each Claude call
    try:
        response = client.messages.create(...)
    except anthropic.RateLimitError as e:
        rate_limit.trip_from_exception(e)
        raise

Scope: the breaker is process-local (a module-level ``threading.Event``
and monotonic timestamp).  It's currently used only by the ingestion
structure phase; the responder has its own request path and is not
wired in — ingest + chat contention is documented as an open item in
the refactor plan but hasn't shown up in practice.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

# Cap on how long trip_from_exception() is willing to honour a
# server-suggested Retry-After.  Prevents a mis-configured header from
# stalling ingest for minutes.
_MAX_PAUSE_SECONDS = 60.0

# Fallback when the 429 response carries no Retry-After header.
_DEFAULT_PAUSE_SECONDS = 5.0


_lock = threading.Lock()
_paused_until: float = 0.0  # monotonic clock; 0 means "not paused"


def wait_if_paused() -> None:
    """Block until the current pause window elapses.  No-op when clear."""
    while True:
        with _lock:
            remaining = _paused_until - time.monotonic()
        if remaining <= 0:
            return
        # Bound each sleep so a concurrent trip() with a longer pause
        # is respected (we re-check _paused_until after waking).
        time.sleep(min(remaining, 1.0))


def trip(seconds: float) -> None:
    """Pause all workers for ``seconds`` from now.  Clamped to the cap."""
    seconds = max(0.0, min(seconds, _MAX_PAUSE_SECONDS))
    if seconds == 0:
        return
    deadline = time.monotonic() + seconds
    with _lock:
        global _paused_until
        if deadline > _paused_until:
            _paused_until = deadline
            logger.info("rate_limit tripped for %.1fs", seconds)


def trip_from_exception(exc: Any) -> None:
    """Extract ``Retry-After`` from an anthropic RateLimitError and trip.

    Falls back to a default pause when the header is absent or
    unparseable.  Accepts any exception shape so call sites don't need
    to type-narrow — a non-RateLimitError just trips the default pause
    (safe upper bound; caller should have already type-guarded).
    """
    retry_after = _DEFAULT_PAUSE_SECONDS
    try:
        response = getattr(exc, "response", None)
        headers = getattr(response, "headers", None) if response is not None else None
        if headers is not None:
            raw = headers.get("retry-after") or headers.get("Retry-After")
            if raw is not None:
                retry_after = float(raw)
    except (TypeError, ValueError):
        pass
    trip(retry_after)


def reset() -> None:
    """Clear the pause window (test helper)."""
    with _lock:
        global _paused_until
        _paused_until = 0.0


__all__ = ["wait_if_paused", "trip", "trip_from_exception", "reset"]
