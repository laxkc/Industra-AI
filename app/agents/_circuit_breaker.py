"""
Session-level circuit breaker (§8.3 of the refactor plan).

If a session sees N Verifier ``BLOCK`` actions within a rolling window of
M seconds, the Orchestrator enters "cautious mode" for that session:

  * Verifier runs BEFORE token streaming, not in parallel.
  * Answers are served only after the Verifier signals ACCEPT.
  * All numeric claims require a matching ``data_hits[]`` entry in
    Evidence (enforced upstream in the Verifier's grounding check).

This is a failsafe for a degraded external model — e.g. a deploy of
Claude Haiku that suddenly regresses on safety prompts.

The tracker is in-memory with per-session keyed deques.  Restarts clear
it, which is the correct behavior (the breaker is a circuit, not a
long-term record).  For multi-worker deployments the same logic could be
migrated to Redis by replacing the deque with a sorted-set-by-score.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


class CircuitBreaker:
    """Per-session rolling-window block counter."""

    def __init__(self, threshold: int = 3, window_sec: int = 600) -> None:
        self._threshold = max(1, int(threshold))
        self._window_sec = max(1, int(window_sec))
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    # ── Mutation ────────────────────────────────────────────────────────────

    def record_block(self, session_id: str, now: float | None = None) -> None:
        """Register a Verifier BLOCK event for ``session_id``."""
        t = time.monotonic() if now is None else float(now)
        with self._lock:
            q = self._events[session_id]
            q.append(t)
            self._evict_expired(q, t)

    def reset(self, session_id: str | None = None) -> None:
        """Clear the tracker.  Pass a session to clear just that one."""
        with self._lock:
            if session_id is None:
                self._events.clear()
            else:
                self._events.pop(session_id, None)

    # ── Queries ─────────────────────────────────────────────────────────────

    def is_cautious(self, session_id: str, now: float | None = None) -> bool:
        """True if the session has tripped the breaker."""
        return self.count(session_id, now=now) >= self._threshold

    def count(self, session_id: str, now: float | None = None) -> int:
        t = time.monotonic() if now is None else float(now)
        with self._lock:
            q = self._events.get(session_id)
            if not q:
                return 0
            self._evict_expired(q, t)
            return len(q)

    # ── Internals ───────────────────────────────────────────────────────────

    def _evict_expired(self, q: deque[float], now: float) -> None:
        cutoff = now - self._window_sec
        while q and q[0] < cutoff:
            q.popleft()


# ── Module-level singleton (config-driven) ──────────────────────────────────

_breaker: CircuitBreaker | None = None
_breaker_lock = threading.Lock()


def get_breaker() -> CircuitBreaker:
    """Lazy-instantiate the global breaker from config values.

    Tests call :func:`set_breaker_for_tests` to swap in a custom instance.
    """
    global _breaker
    if _breaker is not None:
        return _breaker
    with _breaker_lock:
        if _breaker is None:
            from app import config as _cfg
            _breaker = CircuitBreaker(
                threshold=_cfg.CIRCUIT_BREAKER_BLOCKS,
                window_sec=_cfg.CIRCUIT_BREAKER_WINDOW_SEC,
            )
    return _breaker


def set_breaker_for_tests(breaker: CircuitBreaker | None) -> None:
    global _breaker
    with _breaker_lock:
        _breaker = breaker
