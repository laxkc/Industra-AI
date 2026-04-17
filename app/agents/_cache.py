"""
Cache layer for the agent orchestrator.

Four namespaces, mapped to Redis keys when ``AGENT_CACHE_ENABLED=1`` and
a Redis client is reachable; otherwise backed by an in-process LRU that
gracefully degrades to "no-op" so the orchestrator never fails due to
missing Redis.

Namespaces (§9.2 of the refactor plan):

  * ``intent``     — Plan dict, keyed by normalised question.  TTL 1 h.
  * ``retrieval``  — Evidence dict, keyed by (question, doc_ids, expansions).  TTL 5 min.
  * ``rerank``     — Reranker output, keyed by (question, chunk_ids).  TTL 15 min.
  * ``verdict``    — Verification dict, keyed by (answer hash, evidence hash).  TTL 24 h.

Values are JSON-serialised.  Each helper takes the raw payload, hashes
the key deterministically, and stores compact JSON.

The module never imports ``redis`` at top level — that happens lazily
inside ``_get_client()``.  Tests can swap the client out via
``set_client_for_tests``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from typing import Any, Protocol

logger = logging.getLogger(__name__)

# ── Backend protocol ─────────────────────────────────────────────────────────

class _BackendLike(Protocol):
    def get(self, key: str) -> str | None: ...
    def set(self, key: str, value: str, ex: int) -> None: ...


# ── In-memory backend (default when Redis is disabled) ───────────────────────

class _InMemoryBackend:
    """Thread-safe TTL dict.  Zero external dependencies."""

    def __init__(self) -> None:
        self._store: dict[str, tuple[float, str]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> str | None:
        with self._lock:
            row = self._store.get(key)
            if row is None:
                return None
            expires_at, value = row
            if expires_at and expires_at < time.monotonic():
                self._store.pop(key, None)
                return None
            return value

    def set(self, key: str, value: str, ex: int) -> None:
        expires_at = time.monotonic() + max(1, int(ex))
        with self._lock:
            self._store[key] = (expires_at, value)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()


# ── Redis backend (lazy, never breaks the app) ───────────────────────────────

class _RedisBackend:
    def __init__(self, url: str) -> None:
        self._url = url
        self._client: Any = None
        self._lock = threading.Lock()

    def _ensure(self):
        """Instantiate the redis client.  Raises on import failure so the
        caller can fall back to an in-memory backend."""
        if self._client is not None:
            return
        with self._lock:
            if self._client is not None:
                return
            import redis  # type: ignore — raises ImportError if the SDK is missing
            self._client = redis.Redis.from_url(self._url, decode_responses=True)

    def get(self, key: str) -> str | None:
        try:
            self._ensure()
            return self._client.get(key)
        except Exception:
            logger.debug("redis GET failed; treating as miss")
            return None

    def set(self, key: str, value: str, ex: int) -> None:
        try:
            self._ensure()
            self._client.set(key, value, ex=max(1, int(ex)))
        except Exception:
            logger.debug("redis SET failed; dropping write")


# ── Module state ────────────────────────────────────────────────────────────

_backend: _BackendLike | None = None
_backend_lock = threading.Lock()


def _get_backend() -> _BackendLike:
    """Lazy backend selection: Redis if reachable, else in-memory.

    The Redis path is verified with a synchronous set + get round-trip so
    we fail fast to the in-memory fallback when the server is down.  If
    we simply installed ``_RedisBackend`` without probing, all
    subsequent writes would silently drop (the class swallows its own
    exceptions) and reads would always miss — which was the original
    Phase-4 bug: enabling ``AGENT_CACHE_ENABLED`` in tests without a
    live Redis meant ``get_intent`` always returned ``None``.
    """
    global _backend
    if _backend is not None:
        return _backend
    with _backend_lock:
        if _backend is not None:
            return _backend
        from app import config as _cfg
        if not _cfg.AGENT_CACHE_ENABLED:
            _backend = _InMemoryBackend()
            return _backend
        try:
            candidate = _RedisBackend(_cfg.REDIS_URL)
            candidate._ensure()  # raise immediately if ``redis`` is missing.
            probe_key = "prox:cache:_probe"
            candidate.set(probe_key, "1", ex=5)
            if candidate.get(probe_key) != "1":
                raise RuntimeError("Redis probe round-trip failed")
            _backend = candidate
        except Exception as exc:
            logger.info("Redis unavailable for agent cache (%s); using in-memory fallback.", exc)
            _backend = _InMemoryBackend()
    return _backend


def set_client_for_tests(backend: _BackendLike | None) -> None:
    """Install a custom backend for tests.  Pass ``None`` to reset."""
    global _backend
    with _backend_lock:
        _backend = backend


def clear_all_for_tests() -> None:
    """Blow away cached entries in the current backend.  In-memory only."""
    b = _get_backend()
    if isinstance(b, _InMemoryBackend):
        b.clear()


# ── Key hashing ─────────────────────────────────────────────────────────────

def _hash(*parts: Any) -> str:
    """Deterministic short key fragment from arbitrary parts."""
    h = hashlib.sha256()
    for p in parts:
        if isinstance(p, (dict, list)):
            h.update(json.dumps(p, sort_keys=True, default=str).encode("utf-8"))
        else:
            h.update(str(p).encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()[:24]


def _ns_key(ns: str, *parts: Any) -> str:
    return f"prox:agent:{ns}:{_hash(*parts)}"


# ── Typed helpers ───────────────────────────────────────────────────────────

def _getj(ns: str, *parts: Any) -> dict | None:
    raw = _get_backend().get(_ns_key(ns, *parts))
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _setj(ns: str, ttl: int, value: dict, *parts: Any) -> None:
    if value is None:
        return
    try:
        payload = json.dumps(value, default=str)
    except (TypeError, ValueError):
        return
    _get_backend().set(_ns_key(ns, *parts), payload, ttl)


# ── Public API ──────────────────────────────────────────────────────────────
#
# intent cache: question → plan dict
def get_intent(normalised_question: str) -> dict | None:
    return _getj("intent", normalised_question)


def set_intent(normalised_question: str, plan_dict: dict) -> None:
    from app import config as _cfg
    _setj("intent", _cfg.CACHE_INTENT_TTL, plan_dict, normalised_question)


# retrieval cache: (question, doc_ids, expansions) → evidence dict
def get_retrieval(question: str, doc_ids: list[str], expansions: list[str]) -> dict | None:
    return _getj("retrieval", question, doc_ids, expansions)


def set_retrieval(question: str, doc_ids: list[str], expansions: list[str], evidence_dict: dict) -> None:
    from app import config as _cfg
    _setj("retrieval", _cfg.CACHE_RETRIEVAL_TTL, evidence_dict, question, doc_ids, expansions)


# rerank cache: (question, chunk_ids) → list of chunk_ids in reranked order
def get_rerank(question: str, chunk_ids: list[str]) -> list[str] | None:
    raw = _getj("rerank", question, chunk_ids)
    if isinstance(raw, dict) and "order" in raw and isinstance(raw["order"], list):
        return [str(x) for x in raw["order"]]
    return None


def set_rerank(question: str, chunk_ids: list[str], reordered_chunk_ids: list[str]) -> None:
    from app import config as _cfg
    _setj("rerank", _cfg.CACHE_RERANK_TTL, {"order": list(reordered_chunk_ids)}, question, chunk_ids)


# verdict cache: (answer, chunk_ids) → verification dict
def get_verdict(answer_text: str, chunk_ids: list[str]) -> dict | None:
    return _getj("verdict", answer_text, chunk_ids)


def set_verdict(answer_text: str, chunk_ids: list[str], verdict_dict: dict) -> None:
    from app import config as _cfg
    _setj("verdict", _cfg.CACHE_VERDICT_TTL, verdict_dict, answer_text, chunk_ids)
