"""Tests for app.agents._circuit_breaker."""

from __future__ import annotations

import time

import pytest

from app.agents import _circuit_breaker


def test_fresh_breaker_not_cautious():
    br = _circuit_breaker.CircuitBreaker(threshold=3, window_sec=60)
    assert not br.is_cautious("s1")
    assert br.count("s1") == 0


def test_below_threshold_stays_uncautious():
    br = _circuit_breaker.CircuitBreaker(threshold=3, window_sec=60)
    br.record_block("s1")
    br.record_block("s1")
    assert not br.is_cautious("s1")
    assert br.count("s1") == 2


def test_threshold_trips_cautious():
    br = _circuit_breaker.CircuitBreaker(threshold=3, window_sec=60)
    for _ in range(3):
        br.record_block("s1")
    assert br.is_cautious("s1")


def test_different_sessions_independent():
    br = _circuit_breaker.CircuitBreaker(threshold=2, window_sec=60)
    br.record_block("s1")
    br.record_block("s1")
    assert br.is_cautious("s1")
    assert not br.is_cautious("s2")


def test_window_expiry_evicts_old_events():
    br = _circuit_breaker.CircuitBreaker(threshold=2, window_sec=10)
    t = time.monotonic()
    br.record_block("s", now=t - 30)   # outside window
    br.record_block("s", now=t - 5)    # inside window
    assert br.count("s", now=t) == 1
    assert not br.is_cautious("s", now=t)


def test_reset_session_clears_events():
    br = _circuit_breaker.CircuitBreaker(threshold=2, window_sec=60)
    br.record_block("s")
    br.record_block("s")
    br.reset("s")
    assert br.count("s") == 0


def test_reset_all_sessions():
    br = _circuit_breaker.CircuitBreaker(threshold=2, window_sec=60)
    br.record_block("a")
    br.record_block("b")
    br.reset()
    assert br.count("a") == 0
    assert br.count("b") == 0


def test_threshold_minimum_is_one():
    br = _circuit_breaker.CircuitBreaker(threshold=0, window_sec=60)
    # Constructor coerces to 1 — one block trips the breaker.
    br.record_block("s")
    assert br.is_cautious("s")


def test_singleton_get_and_set():
    _circuit_breaker.set_breaker_for_tests(None)
    first = _circuit_breaker.get_breaker()
    second = _circuit_breaker.get_breaker()
    assert first is second  # singleton

    custom = _circuit_breaker.CircuitBreaker(threshold=99, window_sec=99)
    _circuit_breaker.set_breaker_for_tests(custom)
    assert _circuit_breaker.get_breaker() is custom

    _circuit_breaker.set_breaker_for_tests(None)
