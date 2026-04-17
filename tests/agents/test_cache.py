"""Tests for app.agents._cache — in-memory backend + namespaces."""

from __future__ import annotations

import time

import pytest

from app.agents import _cache


@pytest.fixture(autouse=True)
def reset_backend():
    """Force a fresh in-memory backend for every test."""
    from app import config as cfg
    cfg.AGENT_CACHE_ENABLED = False  # default to in-memory path
    _cache.set_client_for_tests(None)
    _cache.clear_all_for_tests()
    yield
    _cache.set_client_for_tests(None)


def test_intent_cache_roundtrip():
    _cache.set_intent("hello", {"intent": "duty_cycle"})
    assert _cache.get_intent("hello") == {"intent": "duty_cycle"}


def test_intent_cache_miss_returns_none():
    assert _cache.get_intent("never seen") is None


def test_intent_cache_keys_are_distinct():
    _cache.set_intent("a", {"v": 1})
    _cache.set_intent("b", {"v": 2})
    assert _cache.get_intent("a") == {"v": 1}
    assert _cache.get_intent("b") == {"v": 2}


def test_retrieval_cache_roundtrip():
    _cache.set_retrieval("q", ["d1"], ["q", "q alt"], {"chunks": ["c1"]})
    assert _cache.get_retrieval("q", ["d1"], ["q", "q alt"]) == {"chunks": ["c1"]}


def test_retrieval_cache_different_docs_different_keys():
    _cache.set_retrieval("q", ["d1"], ["q"], {"chunks": [1]})
    _cache.set_retrieval("q", ["d2"], ["q"], {"chunks": [2]})
    assert _cache.get_retrieval("q", ["d1"], ["q"]) == {"chunks": [1]}
    assert _cache.get_retrieval("q", ["d2"], ["q"]) == {"chunks": [2]}


def test_rerank_cache_roundtrip():
    _cache.set_rerank("q", ["a", "b", "c"], ["c", "a", "b"])
    assert _cache.get_rerank("q", ["a", "b", "c"]) == ["c", "a", "b"]


def test_rerank_cache_malformed_returns_none():
    """If someone wrote a non-dict payload at the rerank key, get returns None."""
    _cache._setj("rerank", 60, {"bogus": True}, "q", ["a"])
    assert _cache.get_rerank("q", ["a"]) is None


def test_verdict_cache_roundtrip():
    _cache.set_verdict("answer", ["c1", "c2"], {"action": "accept"})
    assert _cache.get_verdict("answer", ["c1", "c2"]) == {"action": "accept"}


def test_clear_all_for_tests_empties_in_memory():
    _cache.set_intent("x", {"v": 1})
    _cache.clear_all_for_tests()
    assert _cache.get_intent("x") is None


def test_in_memory_ttl_expiry():
    """Stamp a 1-second entry, advance the monotonic clock, confirm eviction."""
    b = _cache._get_backend()
    assert isinstance(b, _cache._InMemoryBackend)
    b.set("k", "v", ex=1)
    assert b.get("k") == "v"
    # We can't sleep 1s+ fast — instead, poke the internal store with a past expiry.
    with b._lock:
        b._store["k"] = (time.monotonic() - 1, "v")
    assert b.get("k") is None  # eviction on next access


def test_setting_none_value_is_noop():
    _cache._setj("intent", 60, None, "q")
    # Subsequent get should miss because nothing was written.
    assert _cache._getj("intent", "q") is None


def test_key_hash_is_deterministic():
    a = _cache._hash("x", {"k": 1}, [1, 2, 3])
    b = _cache._hash("x", {"k": 1}, [1, 2, 3])
    assert a == b


def test_key_hash_changes_with_input():
    a = _cache._hash("x", {"k": 1})
    b = _cache._hash("x", {"k": 2})
    assert a != b


def test_custom_backend_injection():
    class MemDict:
        def __init__(self): self.d = {}
        def get(self, k): return self.d.get(k)
        def set(self, k, v, ex): self.d[k] = v

    mock = MemDict()
    _cache.set_client_for_tests(mock)
    _cache.set_intent("q", {"v": 1})
    assert _cache.get_intent("q") == {"v": 1}
    # The mock received the write.
    assert any("intent" in k for k in mock.d)
