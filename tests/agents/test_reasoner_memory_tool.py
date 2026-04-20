"""Phase Y-9 — Claude memory tool exposed to reasoner.

Pins six behaviours:

  * ``MEMORY_TOOL`` schema has the required shape + is ONLY included
    in the reasoner's tool list (responder / verifier never see it).
  * ``execute_memory_tool_call`` dispatches view / read / insert / patch
    correctly + rejects invalid shapes without raising.
  * Multi-turn loop: Claude calls ``memory.view`` → handler runs →
    next round Claude calls ``submit_reasoning*`` → scaffold returned;
    ``tool_calls_count`` reflects the loop.
  * Runaway loop caps at ``REASONER_TOOL_TURNS_MAX=3`` with
    ``skipped_reason="tool_loop_exceeded"``.
  * Feature flag off → reasoner stays one-shot (W-10 path).
  * ``session_id=None`` → flag has no effect (flag + session both required).
"""

from __future__ import annotations

import pytest

from app.agents import _memory, reasoner as rz
from app.agents._memory import MEMORY_TOOL, execute_memory_tool_call
from app.schemas.agent import (
    Evidence,
    EvidenceChunk,
    Intent,
    OutputType,
    Plan,
)


# ── Memory tool schema shape + exposure invariant ─────────────────────────

def test_memory_tool_schema_shape():
    assert MEMORY_TOOL["name"] == "memory"
    assert "command" in MEMORY_TOOL["input_schema"]["properties"]
    commands = MEMORY_TOOL["input_schema"]["properties"]["command"]["enum"]
    assert set(commands) == {"view", "read", "insert", "patch"}
    assert MEMORY_TOOL["input_schema"]["required"] == ["command"]


def test_memory_tool_is_not_exposed_to_responder():
    """The responder's tool list must NOT include the memory tool —
    responder stays pure per the Y-v2 anchors."""
    from app.agents import responder as _resp
    # responder.py ships exactly one tool schema, ``submit_response``.
    assert _resp.RESPONDER_TOOL["name"] == "submit_response"
    # Nothing else exported from responder references memory tool.
    assert "memory" not in _resp.RESPONDER_TOOL["name"]


def test_memory_tool_is_not_exposed_to_verifier():
    """Verifier has no tool list — memory tool is a reasoner-only
    surface.  Sanity-check by searching the verifier module for
    ``MEMORY_TOOL`` references."""
    import app.agents.verifier_agent as _ver
    source = open(_ver.__file__).read()
    assert "MEMORY_TOOL" not in source


# ── execute_memory_tool_call dispatch ─────────────────────────────────────

@pytest.fixture(autouse=True)
def fresh_memory():
    _memory.clear_all_for_tests()
    yield
    _memory.clear_all_for_tests()


def test_execute_view_returns_all_namespaces():
    _memory.insert("s1", "session_state", {"last_intent": "setup"})
    _memory.insert("s1", "document_context", {"current_document_id": "doc-a"})
    out = execute_memory_tool_call("s1", {"command": "view"})
    assert out["ok"] is True
    assert set(out["namespaces"].keys()) == {"session_state", "document_context"}


def test_execute_read_returns_single_namespace_content():
    _memory.insert("s2", "session_state", {"last_intent": "setup"})
    out = execute_memory_tool_call("s2", {
        "command": "read", "namespace": "session_state",
    })
    assert out["ok"] is True
    assert out["content"]["last_intent"] == "setup"


def test_execute_insert_writes_and_bumps_version():
    out1 = execute_memory_tool_call("s3", {
        "command": "insert", "namespace": "session_state",
        "content": {"last_intent": "setup"},
    })
    out2 = execute_memory_tool_call("s3", {
        "command": "insert", "namespace": "session_state",
        "content": {"last_intent": "duty_cycle"},
    })
    assert out1["ok"] is True
    assert out2["ok"] is True
    assert out2["version"] > out1["version"]


def test_execute_patch_deep_merges():
    _memory.insert("s4", "session_state", {
        "last_intent": "setup",
        "last_parameters": {"process": "MIG"},
    })
    out = execute_memory_tool_call("s4", {
        "command": "patch", "namespace": "session_state",
        "content": {"last_parameters": {"material": "mild_steel"}},
    })
    assert out["ok"] is True
    stored = _memory.read("s4", "session_state")
    assert stored["last_parameters"] == {
        "process": "MIG", "material": "mild_steel",
    }


def test_execute_rejects_missing_session_id():
    out = execute_memory_tool_call(None, {"command": "view"})
    assert out["ok"] is False
    assert "session_id" in out["error"]


def test_execute_rejects_unknown_command():
    out = execute_memory_tool_call("s5", {"command": "nuke"})
    assert out["ok"] is False
    assert "unknown command" in out["error"]


def test_execute_rejects_insert_without_content():
    out = execute_memory_tool_call("s6", {
        "command": "insert", "namespace": "session_state",
    })
    assert out["ok"] is False


def test_execute_wraps_validation_errors():
    out = execute_memory_tool_call("s7", {
        "command": "insert",
        "namespace": "user_context",
        "content": {"verbosity_preference": "supersonic"},  # invalid
    })
    assert out["ok"] is False
    assert "validation" in out["error"]


# ── Multi-turn loop using a FakeMultiTurnClient ────────────────────────────

class _FakeMultiTurnClient:
    """Fake backend that sequences ``messages_call`` responses.

    Each response is a list of content blocks (``{"type":"tool_use",
    "name":..., "input":..., "id":...}``) with ``stop_reason="tool_use"``.
    Tests queue the responses; the reasoner's loop drives them.
    """

    def __init__(self, responses: list[list[dict]]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, list[dict], list[dict]]] = []

    def messages_call(self, system, messages, tools, **kw):
        from app.agents._llm import MessagesResult
        self.calls.append((system, messages, tools))
        if not self._responses:
            return MessagesResult(content_blocks=[], stop_reason="end_turn", ok=False)
        blocks = self._responses.pop(0)
        return MessagesResult(
            content_blocks=blocks,
            stop_reason="tool_use" if any(b.get("type") == "tool_use" for b in blocks) else "end_turn",
            ok=True,
        )

    # Stubs for the legacy protocol — unused here but required so the
    # Protocol check (duck-typed) passes.
    def tool_call(self, system, user, tool, **kw):  # pragma: no cover
        return None

    def tool_call_detailed(self, system, user, tool, **kw):  # pragma: no cover
        from app.agents._llm import ToolCallResult, TOOL_CALL_ERROR
        return ToolCallResult(None, TOOL_CALL_ERROR)


@pytest.fixture
def enable_claude_memory(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_CLAUDE_TOOL_ENABLED", True)


def _chunks(n: int = 3) -> list[EvidenceChunk]:
    return [
        EvidenceChunk(
            chunk_id=f"c{i}", chunk_type="text", page_number=7 + i,
            section_heading="Specs", text="x", rrf_score=0.2,
        )
        for i in range(n)
    ]


def _plan_default() -> Plan:
    return Plan(
        intent=Intent.SETUP,
        output_type=OutputType.FLOWCHART,
        skill="setup.md", confidence=0.85,
        requires_reasoning=True,
        expected_artifact_type=OutputType.FLOWCHART,
        raw_question="how do I set up?",
    )


def test_memory_tool_loop_claude_reads_then_submits_reasoning(
    enable_claude_memory,
):
    """Round 1: Claude calls memory.view.
    Round 2: Claude calls submit_reasoning with the scaffold."""
    from app.agents import _llm

    _memory.insert("s-loop-1", "session_state", {"last_intent": "setup"})

    client = _FakeMultiTurnClient([
        # Round 1 — memory view.
        [{"type": "tool_use", "id": "t1", "name": "memory",
          "input": {"command": "view"}}],
        # Round 2 — terminal.
        [{"type": "tool_use", "id": "t2", "name": "submit_reasoning",
          "input": {"summary": "walk through the onboarding steps",
                     "key_points": ["unbox", "connect power", "load wire"]}}],
    ])
    _llm.set_client(client)
    try:
        trace = rz.reason(
            _plan_default(),
            Evidence(chunks=_chunks(), data_hits=[]),
            question="how do I set up?",
            session_id="s-loop-1",
        )
    finally:
        _llm.set_client(None)

    assert trace.source == "llm"
    assert trace.summary == "walk through the onboarding steps"
    assert trace.tool_calls_count == 1  # one memory tool call happened
    # Two messages_call invocations: round 1 + round 2.
    assert len(client.calls) == 2
    # Round 2's messages include the tool_result from round 1.
    round2_messages = client.calls[1][1]
    assert any(
        isinstance(m.get("content"), list)
        and any(b.get("type") == "tool_result" for b in m["content"])
        for m in round2_messages
    )


def test_memory_tool_loop_caps_at_three_rounds(enable_claude_memory):
    """Claude keeps calling memory.view forever → loop caps at 3."""
    from app.agents import _llm

    client = _FakeMultiTurnClient([
        [{"type": "tool_use", "id": "t1", "name": "memory", "input": {"command": "view"}}],
        [{"type": "tool_use", "id": "t2", "name": "memory", "input": {"command": "view"}}],
        [{"type": "tool_use", "id": "t3", "name": "memory", "input": {"command": "view"}}],
        # Would be round 4 — never reached.
        [{"type": "tool_use", "id": "t4", "name": "submit_reasoning", "input": {"summary": "late"}}],
    ])
    _llm.set_client(client)
    try:
        trace = rz.reason(
            _plan_default(),
            Evidence(chunks=_chunks(), data_hits=[]),
            question="q",
            session_id="s-loop-cap",
        )
    finally:
        _llm.set_client(None)

    assert trace.skipped_reason == "tool_loop_exceeded"
    assert trace.tool_calls_count == 3
    assert trace.is_empty is True


def test_memory_tool_loop_inserts_via_claude(enable_claude_memory):
    """Claude can write memory mid-loop.  The insert lands in the
    backend with the Layer-2 source convention (tracked at the
    reasoner level — backend doesn't discriminate yet)."""
    from app.agents import _llm

    client = _FakeMultiTurnClient([
        [{"type": "tool_use", "id": "t1", "name": "memory",
          "input": {
              "command": "insert",
              "namespace": "user_context",
              "content": {"process_affinity": "TIG", "detected_from_n_turns": 3},
          }}],
        [{"type": "tool_use", "id": "t2", "name": "submit_reasoning",
          "input": {"summary": "noted the affinity", "key_points": []}}],
    ])
    _llm.set_client(client)
    try:
        rz.reason(
            _plan_default(),
            Evidence(chunks=_chunks(), data_hits=[]),
            question="q", session_id="s-loop-write",
        )
    finally:
        _llm.set_client(None)

    # Layer-2 write landed.
    stored = _memory.read("s-loop-write", "user_context")
    assert stored is not None
    assert stored["process_affinity"] == "TIG"


def test_flag_off_keeps_reasoner_one_shot(monkeypatch):
    """When the Claude-tool flag is off, the reasoner uses
    ``_llm.call_tool_use`` (one-shot) — ``messages_call`` is NEVER
    invoked."""
    from app.agents import _llm
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_CLAUDE_TOOL_ENABLED", False)

    class _OneShotSpy:
        def __init__(self):
            self.tool_call_count = 0
            self.messages_call_count = 0
        def tool_call(self, system, user, tool, **kw):
            self.tool_call_count += 1
            return {"summary": "x", "key_points": []}
        def tool_call_detailed(self, system, user, tool, **kw):  # pragma: no cover
            from app.agents._llm import ToolCallResult, TOOL_CALL_OK
            return ToolCallResult({"summary": "x"}, TOOL_CALL_OK)
        def messages_call(self, system, messages, tools, **kw):
            self.messages_call_count += 1
            from app.agents._llm import MessagesResult
            return MessagesResult(content_blocks=[])

    spy = _OneShotSpy()
    _llm.set_client(spy)
    try:
        rz.reason(
            _plan_default(),
            Evidence(chunks=_chunks(), data_hits=[]),
            question="q", session_id="s-off",
        )
    finally:
        _llm.set_client(None)

    assert spy.tool_call_count == 1
    assert spy.messages_call_count == 0


def test_flag_on_but_no_session_id_stays_one_shot(enable_claude_memory):
    """Even with the flag on, ``session_id=None`` means there's no
    target for Layer-2 writes — reasoner falls back to one-shot."""
    from app.agents import _llm

    class _OneShotSpy:
        def __init__(self):
            self.messages_call_count = 0
        def tool_call(self, system, user, tool, **kw):
            return {"summary": "no session", "key_points": []}
        def tool_call_detailed(self, system, user, tool, **kw):  # pragma: no cover
            from app.agents._llm import ToolCallResult, TOOL_CALL_OK
            return ToolCallResult({"summary": "no session"}, TOOL_CALL_OK)
        def messages_call(self, system, messages, tools, **kw):
            self.messages_call_count += 1
            from app.agents._llm import MessagesResult
            return MessagesResult(content_blocks=[])

    spy = _OneShotSpy()
    _llm.set_client(spy)
    try:
        trace = rz.reason(
            _plan_default(),
            Evidence(chunks=_chunks(), data_hits=[]),
            question="q", session_id=None,
        )
    finally:
        _llm.set_client(None)

    assert spy.messages_call_count == 0
    assert trace.summary == "no session"
    assert trace.tool_calls_count == 0


def test_flag_on_client_without_messages_call_degrades(enable_claude_memory):
    """Clients that don't implement messages_call (legacy fakes) get
    an empty trace with ``skipped_reason="messages_call_unsupported"``
    instead of crashing."""
    from app.agents import _llm

    class _LegacyClient:
        def tool_call(self, system, user, tool, **kw):
            return {"summary": "legacy", "key_points": []}
        def tool_call_detailed(self, system, user, tool, **kw):  # pragma: no cover
            from app.agents._llm import ToolCallResult, TOOL_CALL_OK
            return ToolCallResult({"summary": "legacy"}, TOOL_CALL_OK)
        # Deliberately missing messages_call.

    _llm.set_client(_LegacyClient())
    try:
        trace = rz.reason(
            _plan_default(),
            Evidence(chunks=_chunks(), data_hits=[]),
            question="q", session_id="s-legacy",
        )
    finally:
        _llm.set_client(None)

    assert trace.skipped_reason == "messages_call_unsupported"
    assert trace.is_empty is True
