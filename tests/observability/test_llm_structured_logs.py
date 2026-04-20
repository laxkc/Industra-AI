"""Phase R-6 regression — every ``tool_call`` round-trip emits one
``llm.tool_call`` INFO line that feeds the observability contract in
``docs/backend-testing-plan.md`` §14.2.  Dashboards count these to
spot model / rate-limit / truncation anomalies without having to grep
free-form log text.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

from app.agents import _llm


class _FakeSDKClient:
    def __init__(self, response):
        self._response = response
        self.calls: list[dict] = []

    class _Messages:
        def __init__(self, parent: "_FakeSDKClient"):
            self._parent = parent

        def create(self, **kwargs):
            self._parent.calls.append(kwargs)
            return self._parent._response

    @property
    def messages(self):
        return _FakeSDKClient._Messages(self)


def _install(sdk: _FakeSDKClient) -> _llm._AnthropicClient:
    c = _llm._AnthropicClient(api_key="k")
    c._client = sdk
    _llm.set_client(c)
    return c


def _cleanup() -> None:
    _llm.set_client(None)


def test_tool_call_emits_usage_line_on_success(caplog):
    block = SimpleNamespace(
        type="tool_use", name="submit_response",
        input={"answer_text": "ok", "citations": [], "confidence_band": "medium"},
    )
    sdk = _FakeSDKClient(SimpleNamespace(
        stop_reason="tool_use", content=[block],
        usage=SimpleNamespace(input_tokens=77, output_tokens=123),
    ))
    _install(sdk)
    caplog.set_level(logging.INFO, logger="app.agents._llm")
    try:
        _llm.call_tool_use_detailed(
            system="", user="",
            tool={"name": "submit_response", "input_schema": {}},
            max_tokens=1024, model="test-model",
        )
    finally:
        _cleanup()
    hits = [r for r in caplog.records if "llm.tool_call" in r.message]
    assert len(hits) == 1
    msg = hits[0].message
    assert "stop_reason=tool_use" in msg
    assert "model=test-model" in msg
    assert "input=77" in msg
    assert "output=123" in msg
    assert "max_tokens=1024" in msg
    assert "tool=submit_response" in msg


def test_tool_call_emits_truncation_warning(caplog):
    sdk = _FakeSDKClient(SimpleNamespace(
        stop_reason="max_tokens", content=[],
        usage=SimpleNamespace(input_tokens=50, output_tokens=600),
    ))
    _install(sdk)
    caplog.set_level(logging.WARNING, logger="app.agents._llm")
    try:
        result = _llm.call_tool_use_detailed(
            system="", user="",
            tool={"name": "submit_response", "input_schema": {}},
            max_tokens=600,
        )
    finally:
        _cleanup()
    assert result.truncated is True
    # The INFO usage line AND a truncation WARNING both fire.
    warns = [r for r in caplog.records if "truncated" in r.message.lower()]
    assert len(warns) == 1, f"expected one truncation warning, got {warns}"


def test_tool_call_usage_line_fires_even_on_no_tool_use(caplog):
    sdk = _FakeSDKClient(SimpleNamespace(
        stop_reason="end_turn", content=[],
        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
    ))
    _install(sdk)
    caplog.set_level(logging.INFO, logger="app.agents._llm")
    try:
        _llm.call_tool_use_detailed(
            system="", user="",
            tool={"name": "submit_response", "input_schema": {}},
        )
    finally:
        _cleanup()
    hits = [r for r in caplog.records if "llm.tool_call" in r.message]
    assert len(hits) == 1
    assert "stop_reason=end_turn" in hits[0].message
