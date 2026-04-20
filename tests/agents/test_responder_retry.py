"""Phase R-2 regression — the responder widens its token budget once
on truncation before falling through to the canned fallback, and tags
the fallback with a precise reason code for the orchestrator to raise
as EventType.ERROR (R-3)."""

from __future__ import annotations

from app.agents import _llm, responder as _responder
from app.schemas.agent import (
    Citation,
    Evidence,
    EvidenceChunk,
    Intent,
    OutputType,
    Plan,
)


def _plan() -> Plan:
    return Plan(
        intent=Intent.GENERAL,
        output_type=OutputType.TEXT,
        skill="general.md",
        confidence=0.5,
        tool_calls=[],
        query_expansions=[],
        source="rule",
        raw_question="How do I install a wire spool?",
    )


def _evidence() -> Evidence:
    return Evidence(
        chunks=[
            EvidenceChunk(
                chunk_id=f"c{i}", chunk_type="text", page_number=10 + i,
                section_heading="Setup", text=f"chunk {i} text",
                rrf_score=0.5,
            )
            for i in range(4)
        ],
    )


class _ScriptedClient:
    """Implements only ``tool_call_detailed``.  Each call pops the next
    entry from the script: (reason, tool_input, stop_reason)."""

    def __init__(self, script: list[tuple[str, dict | None, str | None]]):
        self.script = list(script)
        self.calls: list[dict] = []

    def tool_call(self, *a, **kw):
        # Back-compat path — derives the legacy shape from the scripted detail.
        res = self.tool_call_detailed(*a, **kw)
        return res.tool_input if res.reason == _llm.TOOL_CALL_OK else None

    def tool_call_detailed(
        self, system: str, user: str, tool: dict,
        *, model: str | None = None,
        max_tokens: int = 1024, temperature: float = 0.0,
    ) -> _llm.ToolCallResult:
        assert self.script, "ScriptedClient ran out of responses"
        reason, tool_input, stop_reason = self.script.pop(0)
        self.calls.append({"max_tokens": max_tokens, "temperature": temperature})
        return _llm.ToolCallResult(
            tool_input, reason, stop_reason=stop_reason,
            usage={"input_tokens": 0, "output_tokens": max_tokens},
            elapsed_ms=1,
        )


def test_responder_widens_budget_on_first_truncation():
    """Truncation on the first call triggers a widened retry; the
    widened call succeeds and returns a real Response."""
    valid_tool_input = {
        "answer_text": "Install the spool onto the spindle and lock the cover.",
        "citations": [{"page": 14, "section": "Setup", "chunk_id": "c0"}],
        "confidence_band": "medium",
    }
    client = _ScriptedClient([
        (_llm.TOOL_CALL_TRUNCATED, None, "max_tokens"),
        (_llm.TOOL_CALL_OK, valid_tool_input, "tool_use"),
    ])
    _llm.set_client(client)
    try:
        out = _responder.respond(_plan(), _evidence())
    finally:
        _llm.set_client(None)

    # Two LLM calls: first with skill.token_cap, second widened.
    assert len(client.calls) == 2
    first_cap, second_cap = client.calls[0]["max_tokens"], client.calls[1]["max_tokens"]
    assert second_cap > first_cap, (
        f"second call should widen max_tokens; got {second_cap} vs first {first_cap}"
    )
    # Real response, not fallback.
    assert out.skill_used == "general.md"
    assert out.answer_text.startswith("Install the spool")


def test_responder_falls_back_with_max_tokens_tag_on_two_truncations():
    """If both the widened retry AND the repair retry truncate, the
    fallback response is returned, tagged ``responder_max_tokens`` in
    unresolved[] so the orchestrator can emit the right error code."""
    client = _ScriptedClient([
        (_llm.TOOL_CALL_TRUNCATED, None, "max_tokens"),
        (_llm.TOOL_CALL_TRUNCATED, None, "max_tokens"),
        (_llm.TOOL_CALL_TRUNCATED, None, "max_tokens"),
    ])
    _llm.set_client(client)
    try:
        out = _responder.respond(_plan(), _evidence())
    finally:
        _llm.set_client(None)

    assert out.skill_used == "fallback"
    assert "responder_max_tokens" in out.unresolved
    # Citations preserved — user at least gets the pages.
    assert any(isinstance(c, Citation) for c in out.citations)


def test_responder_api_error_produces_api_error_tag():
    """Non-truncation failure (API error) produces the
    ``responder_api_error`` tag — not conflated with max_tokens."""
    client = _ScriptedClient([
        (_llm.TOOL_CALL_ERROR, None, None),
        (_llm.TOOL_CALL_ERROR, None, None),
    ])
    _llm.set_client(client)
    try:
        out = _responder.respond(_plan(), _evidence())
    finally:
        _llm.set_client(None)
    assert out.skill_used == "fallback"
    assert "responder_api_error" in out.unresolved


def test_responder_no_tool_use_produces_no_tool_use_tag():
    """end_turn without a tool_use block (refusal / wrong shape) → the
    ``responder_no_tool_use`` tag."""
    client = _ScriptedClient([
        (_llm.TOOL_CALL_NO_TOOLUSE, None, "end_turn"),
        (_llm.TOOL_CALL_NO_TOOLUSE, None, "end_turn"),
    ])
    _llm.set_client(client)
    try:
        out = _responder.respond(_plan(), _evidence())
    finally:
        _llm.set_client(None)
    assert out.skill_used == "fallback"
    assert "responder_no_tool_use" in out.unresolved


def test_responder_tags_bad_output_when_parse_fails_on_ok_call():
    """When Claude returns a tool_use block but the ``input`` dict is
    malformed (missing/empty answer_text, wrong types), the fallback
    must tag this as ``responder_bad_output`` — NOT the generic
    ``responder_unavailable`` default.  Otherwise the UI has no way to
    render a specific message."""
    # Missing `answer_text` — _parse_tool_output returns None but the
    # LLM call itself was structurally OK.
    bad_dict = {"citations": [], "confidence_band": "medium"}
    client = _ScriptedClient([
        (_llm.TOOL_CALL_OK, bad_dict, "tool_use"),
        (_llm.TOOL_CALL_OK, bad_dict, "tool_use"),
    ])
    _llm.set_client(client)
    try:
        out = _responder.respond(_plan(), _evidence())
    finally:
        _llm.set_client(None)
    assert out.skill_used == "fallback"
    assert "responder_bad_output" in out.unresolved, (
        f"expected responder_bad_output tag, got unresolved={out.unresolved}"
    )


def test_responder_succeeds_on_first_call_no_extra_retries():
    """The widen-retry must NOT fire when the first attempt already
    succeeded — keeps happy-path latency unchanged."""
    valid = {
        "answer_text": "Short answer", "citations": [], "confidence_band": "high",
    }
    client = _ScriptedClient([(_llm.TOOL_CALL_OK, valid, "tool_use")])
    _llm.set_client(client)
    try:
        out = _responder.respond(_plan(), _evidence())
    finally:
        _llm.set_client(None)
    assert len(client.calls) == 1
    assert out.skill_used == "general.md"
