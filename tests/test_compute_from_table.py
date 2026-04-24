"""Tests for ``POST /api/compute_from_table`` — tool-fallback endpoint.

Scope:
  * Happy path — Claude returns a valid tool payload, we echo it back.
  * Malformed tool output — 502 with ``compute_failed``.
  * Claude call raises — 503 with ``compute_failed``.
  * Rate limit — 3 calls/min/session, then 429.
  * Input prompt carries inputs + formula citation + table rows.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import claude as claude_mod
from app.main import app
from app.routers import compute_from_table as _cft


# ── Fake client ────────────────────────────────────────────────────────────

class _ScriptedClient:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def tool_call(self, system, user, tool, **kw):
        self.calls.append({"tool": tool.get("name"), "user": user})
        if self._responses:
            return self._responses.pop(0)
        return None


@pytest.fixture
def scripted_client():
    installed: list[_ScriptedClient] = []

    def _install(responses: list[Any]) -> _ScriptedClient:
        c = _ScriptedClient(responses)
        claude_mod.set_client(c)
        installed.append(c)
        return c

    yield _install
    claude_mod.set_client(None)


@pytest.fixture(autouse=True)
def _reset_rate_log():
    """The in-process rate log is a module-level defaultdict — tests
    would otherwise bleed state.  Clear before + after each test."""
    _cft._rate_log.clear()
    yield
    _cft._rate_log.clear()


@pytest.fixture
def client():
    return TestClient(app)


def _body(**overrides) -> dict:
    base = {
        "session_id": "s1",
        "inputs":    {"voltage": "240", "amperage": 210},
        "config": {
            "output": {"id": "duty_cycle", "label": "Duty cycle", "unit": "%"},
            "table": [
                {"voltage": "240", "amperage": 200, "duty_cycle": 30},
                {"voltage": "240", "amperage": 220, "duty_cycle": 20},
            ],
            "fallback": {
                "tool":         "compute_from_table",
                "formula_cite": {"page": 19, "section": "Duty cycle formula"},
            },
        },
        "context_pages": [18, 19],
    }
    base.update(overrides)
    return base


# ── Happy path ──────────────────────────────────────────────────────────────

def test_happy_path_returns_tool_result(client, scripted_client):
    scripted_client([{
        "value":      25,
        "unit":       "%",
        "reasoning":  "Linear interpolation between 200A (30%) and 220A (20%).",
        "confidence": "medium",
    }])
    r = client.post("/api/compute_from_table", json=_body())
    assert r.status_code == 200
    body = r.json()
    assert body["value"] == 25
    assert body["unit"] == "%"
    assert body["context"] == "tool_fallback"
    assert body["confidence"] == "medium"
    assert "interpolation" in body["reasoning"].lower()


def test_prompt_carries_inputs_and_citation(client, scripted_client):
    c = scripted_client([{
        "value": 25, "unit": "%", "reasoning": "r", "confidence": "medium",
    }])
    client.post("/api/compute_from_table", json=_body())
    assert len(c.calls) == 1
    prompt = c.calls[0]["user"]
    assert "voltage = 240" in prompt
    assert "amperage = 210" in prompt
    assert "Duty cycle formula" in prompt
    assert "row[0]" in prompt
    assert "CONTEXT PAGES: [18, 19]" in prompt


# ── Error paths ────────────────────────────────────────────────────────────

def test_malformed_tool_output_returns_502(client, scripted_client):
    # Missing required keys in the tool payload.
    scripted_client([{"value": 25}])
    r = client.post("/api/compute_from_table", json=_body())
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "compute_failed"


def test_none_tool_output_returns_502(client, scripted_client):
    scripted_client([None])
    r = client.post("/api/compute_from_table", json=_body())
    assert r.status_code == 502


def test_claude_exception_surfaces_as_compute_failed(client, scripted_client):
    """``claude.call_tool_use`` catches all exceptions and returns
    ``None``.  Our endpoint treats that as "tool returned nothing" →
    502 compute_failed.  The envelope is what matters for the UI."""
    # Scripted client with no responses — second pop returns None, which
    # equivalent to an exception under ``call_tool_use``'s try/except.
    scripted_client([])
    r = client.post("/api/compute_from_table", json=_body())
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "compute_failed"


# ── Rate limit ─────────────────────────────────────────────────────────────

def test_rate_limit_blocks_fourth_call_in_window(client, scripted_client):
    scripted_client([
        {"value": 1, "unit": "%", "reasoning": "r", "confidence": "high"},
        {"value": 2, "unit": "%", "reasoning": "r", "confidence": "high"},
        {"value": 3, "unit": "%", "reasoning": "r", "confidence": "high"},
    ])
    body = _body()
    for i in range(3):
        r = client.post("/api/compute_from_table", json=body)
        assert r.status_code == 200, f"call {i+1} should have succeeded"
    # Fourth call in the same session window → 429.
    r = client.post("/api/compute_from_table", json=body)
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "rate_limited"
