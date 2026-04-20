"""Phase R-2 regression — the LLM client observes ``stop_reason`` and
``usage`` so callers can distinguish a max_tokens truncation from a
real error.  Without this the responder can't retry with a widened
budget and every truncation masquerades as ``None``.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

from app.agents import _llm


def _mk_response(
    *,
    stop_reason: str,
    content: list,
    input_tokens: int = 42,
    output_tokens: int = 100,
) -> SimpleNamespace:
    """Shape-compatible stand-in for the Anthropic SDK's Message object."""
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=content,
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
    )


class _FakeSDKClient:
    def __init__(self, responses: list):
        self.responses = list(responses)
        self.calls: list[dict] = []

    class _Messages:
        def __init__(self, parent: "_FakeSDKClient"):
            self._parent = parent

        def create(self, **kwargs):
            self._parent.calls.append(kwargs)
            return self._parent.responses.pop(0)

    @property
    def messages(self):
        return _FakeSDKClient._Messages(self)


def _install(sdk: _FakeSDKClient):
    """Bypass lazy construction — hand the fake SDK to _AnthropicClient."""
    client = _llm._AnthropicClient(api_key="test-key")
    client._client = sdk  # already-"ensured" state
    _llm.set_client(client)
    return client


def _cleanup():
    _llm.set_client(None)


def test_max_tokens_without_tool_use_is_distinguishable():
    sdk = _FakeSDKClient([
        _mk_response(stop_reason="max_tokens", content=[]),
    ])
    _install(sdk)
    try:
        result = _llm.call_tool_use_detailed(
            system="", user="",
            tool={"name": "submit_response", "input_schema": {}},
            max_tokens=100,
        )
    finally:
        _cleanup()
    assert result.reason == _llm.TOOL_CALL_TRUNCATED
    assert result.truncated is True
    assert bool(result) is False  # falsy — callers' `if not result` still works.
    assert result.stop_reason == "max_tokens"
    assert result.usage == {"input_tokens": 42, "output_tokens": 100}


def test_tool_use_block_accepted_when_stop_reason_tool_use():
    block = SimpleNamespace(
        type="tool_use", name="submit_response",
        input={"answer_text": "hi", "citations": [], "confidence_band": "high"},
    )
    sdk = _FakeSDKClient([
        _mk_response(stop_reason="tool_use", content=[block]),
    ])
    _install(sdk)
    try:
        result = _llm.call_tool_use_detailed(
            system="", user="",
            tool={"name": "submit_response", "input_schema": {}},
            max_tokens=1024,
        )
    finally:
        _cleanup()
    assert result.reason == _llm.TOOL_CALL_OK
    assert result.tool_input == {"answer_text": "hi", "citations": [], "confidence_band": "high"}
    assert bool(result) is True


def test_no_tool_use_block_when_stop_reason_end_turn():
    """end_turn without a tool_use block is a refusal / other failure,
    not a truncation — caller should NOT widen-and-retry."""
    sdk = _FakeSDKClient([
        _mk_response(stop_reason="end_turn", content=[]),
    ])
    _install(sdk)
    try:
        result = _llm.call_tool_use_detailed(
            system="", user="",
            tool={"name": "submit_response", "input_schema": {}},
        )
    finally:
        _cleanup()
    assert result.reason == _llm.TOOL_CALL_NO_TOOLUSE
    assert result.truncated is False


def test_usage_line_emitted(caplog):
    block = SimpleNamespace(
        type="tool_use", name="submit_response",
        input={"answer_text": "x", "citations": [], "confidence_band": "high"},
    )
    sdk = _FakeSDKClient([
        _mk_response(stop_reason="tool_use", content=[block], input_tokens=11, output_tokens=22),
    ])
    _install(sdk)
    caplog.set_level(logging.INFO, logger="app.agents._llm")
    try:
        _llm.call_tool_use_detailed(
            system="", user="",
            tool={"name": "submit_response", "input_schema": {}},
            max_tokens=512,
        )
    finally:
        _cleanup()
    msgs = [r.message for r in caplog.records if "llm.tool_call" in r.message]
    assert len(msgs) == 1
    assert "stop_reason=tool_use" in msgs[0]
    assert "input=11" in msgs[0]
    assert "output=22" in msgs[0]
    assert "max_tokens=512" in msgs[0]
    assert "tool=submit_response" in msgs[0]


def test_legacy_tool_call_still_returns_dict_or_none():
    """Pre-Phase-R callers that store the return of ``tool_call``
    continue to get a dict on success / None on failure."""
    block = SimpleNamespace(
        type="tool_use", name="submit_response",
        input={"answer_text": "x", "citations": [], "confidence_band": "high"},
    )
    sdk = _FakeSDKClient([
        _mk_response(stop_reason="tool_use", content=[block]),
        _mk_response(stop_reason="max_tokens", content=[]),
    ])
    client = _install(sdk)
    try:
        ok = client.tool_call(
            system="", user="",
            tool={"name": "submit_response", "input_schema": {}},
        )
        trunc = client.tool_call(
            system="", user="",
            tool={"name": "submit_response", "input_schema": {}},
        )
    finally:
        _cleanup()
    assert ok == {"answer_text": "x", "citations": [], "confidence_band": "high"}
    assert trunc is None
