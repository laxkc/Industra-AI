"""Responder × Anthropic memory-tool integration.

Verifies that with ``MEMORY_TOOL_ENABLED=True`` the responder's primary
Claude call routes through ``call_tool_use_with_memory`` (passing a
per-session ``SessionMemoryTool``) — and falls back to the legacy
single-shot call when the flag is off.

Scope is narrow on purpose: handler correctness is covered by
``test_memory_tool.py``; here we only prove the wiring.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app import claude as claude_mod, config as _cfg
from app.claude.memory_tool import SessionMemoryTool


# ── Recording fake client ──────────────────────────────────────────────────

class _RecordingClient:
    """Fake client that returns scripted responses + records which path
    (single-shot vs memory-loop) the responder hit."""

    def __init__(self, scripted: list[Any]) -> None:
        self._scripted = list(scripted)
        self.tool_call_count = 0
        self.tool_call_with_memory_count = 0
        self.last_memory_tool: SessionMemoryTool | None = None

    def tool_call(self, system, user, tool, **kw):
        self.tool_call_count += 1
        return self._next()

    def tool_call_with_memory(self, system, user, tool, memory_tool, **kw):
        self.tool_call_with_memory_count += 1
        self.last_memory_tool = memory_tool
        # W-21 contract: return ``(result, reason)``; "ok" when result
        # is non-None, "no_progress" otherwise.
        result = self._next()
        return result, ("ok" if result is not None else "no_progress")

    def _next(self):
        if self._scripted:
            return self._scripted.pop(0)
        return None


@pytest.fixture
def recording_client():
    installed: list[_RecordingClient] = []

    def _install(scripted: list[Any]) -> _RecordingClient:
        c = _RecordingClient(scripted)
        claude_mod.set_client(c)
        installed.append(c)
        return c

    yield _install
    claude_mod.set_client(None)


def _mock_pipeline(monkeypatch):
    from app import retrieval as _r
    import app.responder as _resp
    from app.retrieval import RetrievalResult

    hits = [RetrievalResult(
        chunk_id="c1", chunk_type="text", page_number=7,
        section_heading="Specs", text="Stick angle 15°.",
        rrf_score=0.9, image_path=None,
        semantic_rank=1, lexical_rank=1,
    )]
    monkeypatch.setattr(_r, "retrieve", lambda *a, **kw: list(hits))
    monkeypatch.setattr(_resp, "retrieve", lambda *a, **kw: list(hits))
    monkeypatch.setattr(_resp, "load_history", lambda _sid: [])
    monkeypatch.setattr(_resp, "_document_is_ready", lambda _doc_id: True)


def _text_response() -> dict:
    return {
        "answer_text": "Duty cycle is 25%.",
        "artifact_type": "text",
        "artifact_payload": None,
        "citations": [{"page": 7, "section": "Specs"}],
        "confidence_band": "high",
        "safety_notes": [],
    }


def _call(question: str = "What is the duty cycle?", session_id: str = "s-mem"):
    from app.responder import answer_turn
    return answer_turn(
        question=question, session_id=session_id, document_id="d1", history=[],
    )


# ── Wiring proofs ──────────────────────────────────────────────────────────

def test_flag_off_routes_through_single_shot_call(
    recording_client, monkeypatch, tmp_path,
):
    """Master flag OFF (the default) → responder must use the legacy
    ``tool_call`` path; the memory-loop variant is never invoked."""
    monkeypatch.setattr(_cfg, "MEMORY_TOOL_ENABLED", False)
    monkeypatch.setattr(_cfg, "MEMORIES_DIR", tmp_path)
    _mock_pipeline(monkeypatch)
    client = recording_client([
        {"intent": "question"},
        _text_response(),
        {"suggestions": ["a", "b"]},
    ])
    _call()
    assert client.tool_call_count >= 2     # intent + responder
    assert client.tool_call_with_memory_count == 0
    assert client.last_memory_tool is None


def test_flag_on_routes_responder_call_through_memory_loop(
    recording_client, monkeypatch, tmp_path,
):
    """Master flag ON → the responder's primary Claude call goes
    through ``tool_call_with_memory`` with a per-session memory tool.
    Other Claude calls (intent, suggest) stay single-shot."""
    monkeypatch.setattr(_cfg, "MEMORY_TOOL_ENABLED", True)
    monkeypatch.setattr(_cfg, "SESSION_MEMORY_READ_ENABLED", True)
    monkeypatch.setattr(_cfg, "SESSION_MEMORY_WRITE_ENABLED", True)
    monkeypatch.setattr(_cfg, "MEMORIES_DIR", tmp_path)
    _mock_pipeline(monkeypatch)
    client = recording_client([
        {"intent": "question"},     # intent (single-shot)
        _text_response(),           # responder (memory-loop)
        {"suggestions": ["a", "b"]},  # suggest (single-shot)
    ])
    _call(session_id="s-mem-on")
    # Intent + suggest are single-shot; only the primary responder call
    # uses the memory-loop variant.
    assert client.tool_call_with_memory_count == 1
    # Memory tool was correctly scoped to the session id.
    assert client.last_memory_tool is not None
    assert isinstance(client.last_memory_tool, SessionMemoryTool)
    assert client.last_memory_tool._session_root.name == "s-mem-on"


def test_read_disabled_falls_back_to_single_shot(
    recording_client, monkeypatch, tmp_path,
):
    """``SESSION_MEMORY_READ_ENABLED=False`` overrides even when the
    master flag is on — no memory tool is registered."""
    monkeypatch.setattr(_cfg, "MEMORY_TOOL_ENABLED", True)
    monkeypatch.setattr(_cfg, "SESSION_MEMORY_READ_ENABLED", False)
    monkeypatch.setattr(_cfg, "MEMORIES_DIR", tmp_path)
    _mock_pipeline(monkeypatch)
    client = recording_client([
        {"intent": "question"},
        _text_response(),
        {"suggestions": ["a", "b"]},
    ])
    _call()
    assert client.tool_call_with_memory_count == 0


def test_writes_disabled_passes_through_to_memory_tool(
    recording_client, monkeypatch, tmp_path,
):
    """``SESSION_MEMORY_WRITE_ENABLED=False`` keeps the loop running
    (Claude can still ``view``) but write commands are blocked at the
    handler level.  Wire-level proof: the SessionMemoryTool is built
    with ``writes_enabled=False``."""
    monkeypatch.setattr(_cfg, "MEMORY_TOOL_ENABLED", True)
    monkeypatch.setattr(_cfg, "SESSION_MEMORY_READ_ENABLED", True)
    monkeypatch.setattr(_cfg, "SESSION_MEMORY_WRITE_ENABLED", False)
    monkeypatch.setattr(_cfg, "MEMORIES_DIR", tmp_path)
    _mock_pipeline(monkeypatch)
    recording = recording_client([
        {"intent": "question"},
        _text_response(),
        {"suggestions": ["a", "b"]},
    ])
    _call()
    assert recording.last_memory_tool is not None
    assert recording.last_memory_tool._writes_enabled is False


def test_session_delete_cleans_up_memory_directory(tmp_path):
    """End-to-end: deleting a session removes the memory directory."""
    sid = "doomed-session"
    SessionMemoryTool(sid, tmp_path)._ensure_session_dir()
    (tmp_path / sid / "secret.md").write_text("data")
    assert (tmp_path / sid).exists()

    from app.claude.memory_tool import cleanup_session_memory
    cleanup_session_memory(sid, tmp_path)
    assert not (tmp_path / sid).exists()
