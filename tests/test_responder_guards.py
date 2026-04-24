"""R-2 — document + zero-hit guards.

Two short-circuits before the Claude responder call:

  * Document readiness guard (``_document_is_ready``):
      - missing ``document_id``  → error code ``no_document`` / reason
        ``no_document_id``.
      - document_id not in ``documents`` table (or status != embedded)
        → error code ``no_document`` / reason ``document_not_embedded``.

  * Zero-hit short-circuit: retrieval returned no chunks → templated
    low-confidence "nothing found" answer, no Claude call.

The guards fire AFTER intent detection (so the plan event emits
normally) and BEFORE retrieval / the responder skill call.
"""

from __future__ import annotations

from typing import Any

import pytest

from app import claude as claude_mod


# ── Fake client ────────────────────────────────────────────────────────────

class _ScriptedClient:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def tool_call(self, system, user, tool, **kw):
        self.calls.append({
            "tool": tool.get("name"),
            "max_tokens": kw.get("max_tokens"),
        })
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


# ── Helpers ────────────────────────────────────────────────────────────────

def _mock_history(monkeypatch):
    import app.responder as _resp
    monkeypatch.setattr(_resp, "load_history", lambda _sid: [])


def _mock_retrieval(monkeypatch, hits):
    from app import retrieval as _r
    import app.responder as _resp
    fake = lambda *a, **kw: list(hits)
    monkeypatch.setattr(_r, "retrieve", fake)
    monkeypatch.setattr(_resp, "retrieve", fake)


def _set_document_ready(monkeypatch, ready: bool):
    import app.responder as _resp
    monkeypatch.setattr(_resp, "_document_is_ready", lambda _doc_id: ready)


def _valid_intent_response(intent: str = "question") -> dict:
    return {"intent": intent}


def _call(question: str = "What's the duty cycle?", document_id: str | None = "d1"):
    from app.responder import answer_turn
    return answer_turn(
        question=question, session_id="s1", document_id=document_id, history=[],
    )


def _primary_calls(client) -> list[dict]:
    return [c for c in client.calls if c["tool"] in
            ("classify_intent", "submit_response")]


def _errors(result) -> list[dict]:
    return [e for e in result.events if e.get("type") == "error"]


# ── Guard 1: missing document_id ──────────────────────────────────────────

def test_missing_document_id_emits_no_document_error(scripted_client, monkeypatch):
    _mock_history(monkeypatch)
    # Still need intent classification to reach the doc guard.
    client = scripted_client([_valid_intent_response("question")])
    result = _call(document_id=None)

    assert result.response is None
    assert result.error == "no_document"
    errs = _errors(result)
    assert errs
    p = errs[0]["payload"]
    assert p["code"] == "no_document"
    assert p["reason"] == "no_document_id"
    assert p["retryable"] is False
    # Only the intent call ran — retrieval + responder never fire.
    assert len(_primary_calls(client)) == 1


# ── Guard 2: document exists but not embedded ─────────────────────────────

def test_unready_document_emits_retryable_error(scripted_client, monkeypatch):
    _mock_history(monkeypatch)
    _set_document_ready(monkeypatch, False)
    client = scripted_client([_valid_intent_response("question")])
    result = _call(document_id="d1")

    assert result.response is None
    assert result.error == "no_document"
    errs = _errors(result)
    assert errs
    p = errs[0]["payload"]
    assert p["code"] == "no_document"
    assert p["reason"] == "document_not_embedded"
    # retryable=True — user can wait for ingestion to finish and try again.
    assert p["retryable"] is True
    # Only intent call.
    assert len(_primary_calls(client)) == 1


def test_ready_document_proceeds_past_guard(scripted_client, monkeypatch):
    """Sanity: when readiness check passes, execution continues."""
    _mock_history(monkeypatch)
    _set_document_ready(monkeypatch, True)
    _mock_retrieval(monkeypatch, [
        # non-empty hit so we don't trigger the zero-hit short-circuit
        _build_hit(),
    ])
    client = scripted_client([
        _valid_intent_response("question"),
        {
            "answer_text":   "Duty cycle is 25%.",
            "citations":     [{"page": 7, "section": "Specs"}],
            "artifact_type": "text",
            "artifact_payload": None,
            "confidence_band": "high",
            "safety_notes":  [],
        },
    ])
    result = _call()
    assert result.response is not None
    assert not _errors(result)


# ── Guard 3: zero retrieved hits ──────────────────────────────────────────

def test_zero_hits_short_circuits_to_templated_answer(scripted_client, monkeypatch):
    _mock_history(monkeypatch)
    _set_document_ready(monkeypatch, True)
    _mock_retrieval(monkeypatch, [])   # zero hits

    # Only an intent call should fire — no submit_response.
    client = scripted_client([_valid_intent_response("question")])
    result = _call("What is the duty cycle at 500A?")

    assert result.response is not None
    assert result.response.confidence_band == "low"
    assert "couldn't find" in result.response.answer_text.lower()
    # No citations, no artifact.
    assert result.response.citations == []
    assert result.response.artifact_payload is None
    # No submit_response call — Claude was spared.
    primary = _primary_calls(client)
    assert len(primary) == 1
    assert primary[0]["tool"] == "classify_intent"
    # Token event emitted; no error.
    kinds = [e["type"] for e in result.events]
    assert "token" in kinds
    assert "error" not in kinds


def test_zero_hits_still_emits_evidence_event(scripted_client, monkeypatch):
    """The evidence event still fires with chunks=0 so the frontend's
    thinking trail can show the empty-retrieval state."""
    _mock_history(monkeypatch)
    _set_document_ready(monkeypatch, True)
    _mock_retrieval(monkeypatch, [])
    scripted_client([_valid_intent_response("question")])
    result = _call()

    ev = [e for e in result.events if e["type"] == "evidence"]
    assert ev
    assert ev[0]["payload"]["chunks"] == 0
    assert ev[0]["payload"]["pages"] == []


# ── Intent ordering invariant ────────────────────────────────────────────

def test_unclear_intent_still_takes_priority_over_guards(
    scripted_client, monkeypatch,
):
    """Clarification path runs BEFORE the doc guard so users can
    still ask broad questions without a document loaded."""
    _mock_history(monkeypatch)
    # Clarify skill call follows the intent call.
    client = scripted_client([
        _valid_intent_response("unclear"),
        {"questions": ["What process?", "What material?"]},
    ])
    result = _call(document_id=None)    # no document

    # Clarification path wins; no no_document error.
    assert not _errors(result)
    kinds = [e["type"] for e in result.events]
    assert "clarification" in kinds


# ── Helper ────────────────────────────────────────────────────────────────

def _build_hit():
    from app.retrieval import RetrievalResult
    return RetrievalResult(
        chunk_id="c1", chunk_type="text", page_number=7,
        section_heading="Specs", text="Duty cycle 25% at 200 A.",
        rrf_score=0.9, image_path=None,
        semantic_rank=1, lexical_rank=1,
    )
