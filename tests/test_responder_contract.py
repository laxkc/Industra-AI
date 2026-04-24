"""R-5 — strict artifact-intent contract.

When the planner's intent maps to a non-text output type but the
responder comes back without a valid artifact, emit an explicit
``error`` event instead of silently downgrading to a ``token`` with
plain prose.  Pre-R-5 the downgrade happened silently and the UI
showed a text paragraph where the user asked for a diagram.

Scope of the strict check:
  * ``intent == "diagram"`` → error code ``diagram_generation_failed``.
  * other non-text intents (future) → ``artifact_empty_after_normalise``.
  * text intents (setup / troubleshooting / question / safety) are
    unaffected — they legitimately answer in prose.

Reason codes for telemetry:
  * ``payload_missing`` — Claude omitted ``artifact_payload`` entirely.
  * ``artifact_type_text_for_nontext_intent`` — Claude returned
    ``artifact_type: "text"`` when the intent wanted SVG/Mermaid.
  * ``payload_empty_dict`` / ``payload_empty_string`` — raw payload
    was structurally empty.
  * ``normalise_returned_empty`` — the normaliser rejected the shape
    (e.g. unrecognised wrapper key).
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
        self.calls.append({"tool": tool.get("name")})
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

def _mock_pipeline(monkeypatch):
    """Stub retrieval + history + doc-readiness so we can drive the
    responder through to the Claude call without needing the real
    stack."""
    from app import retrieval as _r
    import app.responder as _resp
    from app.retrieval import RetrievalResult

    hits = [RetrievalResult(
        chunk_id="c1", chunk_type="text", page_number=7,
        section_heading="Specs", text="Stick angle: 15 degrees.",
        rrf_score=0.9, image_path=None,
        semantic_rank=1, lexical_rank=1,
    )]
    fake = lambda *a, **kw: list(hits)
    monkeypatch.setattr(_r, "retrieve", fake)
    monkeypatch.setattr(_resp, "retrieve", fake)
    monkeypatch.setattr(_resp, "load_history", lambda _sid: [])
    monkeypatch.setattr(_resp, "_document_is_ready", lambda _doc_id: True)


def _call(question: str = "Draw a diagram", **kw):
    from app.responder import answer_turn
    return answer_turn(
        question=question,
        session_id=kw.get("session_id", "s1"),
        document_id=kw.get("document_id", "d1"),
        history=[],
    )


def _errors(result) -> list[dict]:
    return [e for e in result.events if e.get("type") == "error"]


# ── Diagram: payload_missing ────────────────────────────────────────────────

def test_diagram_intent_missing_payload_emits_error(scripted_client, monkeypatch):
    """Claude classified the intent as diagram, then omitted
    artifact_payload entirely (the live Haiku truncation bug)."""
    _mock_pipeline(monkeypatch)
    scripted_client([
        {"intent": "diagram"},
        # No artifact_payload at all — Haiku's silent truncation.
        {
            "answer_text": "A safety hazards diagram.",
            "artifact_type": "diagram_spatial",
            # artifact_payload missing
            "citations": [{"page": 7, "section": "Specs"}],
            "confidence_band": "medium",
        },
        # R-4 primary retry returns the same broken shape, and the
        # diagram widen-retry also fails.  Three identical responses
        # let us exercise the final failure mode.
        {
            "answer_text": "A safety hazards diagram.",
            "artifact_type": "diagram_spatial",
            "citations": [{"page": 7, "section": "Specs"}],
            "confidence_band": "medium",
        },
        {
            "answer_text": "A safety hazards diagram.",
            "artifact_type": "diagram_spatial",
            "citations": [{"page": 7, "section": "Specs"}],
            "confidence_band": "medium",
        },
    ])
    result = _call("Draw a diagram of the safety hazards")

    errs = _errors(result)
    assert errs, "expected an error event; got none"
    p = errs[0]["payload"]
    assert p["code"] == "diagram_generation_failed"
    assert p["reason"] == "payload_missing"
    assert p["intent"] == "diagram"
    assert p["expected_output_type"] == "diagram_spatial"
    assert p["retryable"] is True
    # Token event was NOT emitted — the silent downgrade is gone.
    kinds = [e["type"] for e in result.events]
    assert "token" not in kinds
    assert "artifact" not in kinds


# ── Diagram: artifact_type downgraded to text ──────────────────────────────

def test_diagram_intent_artifact_type_text_emits_error(
    scripted_client, monkeypatch,
):
    """Claude refused to produce SVG, returned artifact_type='text'."""
    _mock_pipeline(monkeypatch)
    scripted_client([
        {"intent": "diagram"},
        {
            "answer_text": "I'll describe it in prose instead.",
            "artifact_type": "text",
            "artifact_payload": None,
            "citations": [],
            "confidence_band": "medium",
        },
        # Primary retry also fails the same way.
        {
            "answer_text": "Describing again.",
            "artifact_type": "text",
            "artifact_payload": None,
            "citations": [],
            "confidence_band": "medium",
        },
    ])
    result = _call()

    errs = _errors(result)
    assert errs
    p = errs[0]["payload"]
    assert p["code"] == "diagram_generation_failed"
    assert p["reason"] == "artifact_type_text_for_nontext_intent"


# ── Diagram: payload is an empty dict ──────────────────────────────────────

def test_diagram_intent_empty_dict_emits_error(scripted_client, monkeypatch):
    _mock_pipeline(monkeypatch)
    scripted_client([
        {"intent": "diagram"},
        {
            "answer_text": "A diagram.",
            "artifact_type": "diagram_spatial",
            "artifact_payload": {},   # empty
            "citations": [],
            "confidence_band": "medium",
        },
        {
            "answer_text": "A diagram.",
            "artifact_type": "diagram_spatial",
            "artifact_payload": {},
            "citations": [],
            "confidence_band": "medium",
        },
    ])
    result = _call()

    errs = _errors(result)
    assert errs
    p = errs[0]["payload"]
    assert p["code"] == "diagram_generation_failed"
    # Normaliser was handed an empty dict but still reached it;
    # the reason code maps to the concrete shape check.
    assert p["reason"] in (
        "payload_empty_dict", "normalise_returned_empty",
    )


# ── Diagram: wrapper with empty content ───────────────────────────────────

def test_diagram_intent_wrapper_with_empty_content_emits_error(
    scripted_client, monkeypatch,
):
    """``{"content": ""}`` is structurally non-empty but the value
    is blank — R-5's ``_is_empty_content`` catches this."""
    _mock_pipeline(monkeypatch)
    scripted_client([
        {"intent": "diagram"},
        {
            "answer_text": "A diagram.",
            "artifact_type": "diagram_spatial",
            "artifact_payload": {"content": ""},
            "citations": [],
            "confidence_band": "medium",
        },
        {
            "answer_text": "A diagram.",
            "artifact_type": "diagram_spatial",
            "artifact_payload": {"content": ""},
            "citations": [],
            "confidence_band": "medium",
        },
    ])
    result = _call()

    errs = _errors(result)
    assert errs
    assert errs[0]["payload"]["code"] == "diagram_generation_failed"


# ── Diagram: happy path (artifact produced) ───────────────────────────────

def test_diagram_intent_with_valid_svg_emits_artifact_not_error(
    scripted_client, monkeypatch,
):
    _mock_pipeline(monkeypatch)
    scripted_client([
        {"intent": "diagram"},
        {
            "answer_text": "Here's the diagram.",
            "artifact_type": "diagram_spatial",
            "artifact_payload": {"content": "<svg viewBox='0 0 10 10'/>"},
            "citations": [{"page": 7, "section": "Specs"}],
            "confidence_band": "high",
        },
    ])
    result = _call()

    assert not _errors(result)
    # Artifact event fired.
    kinds = [e["type"] for e in result.events]
    assert "artifact" in kinds
    assert "token" not in kinds


# ── Text-class intents are unaffected ─────────────────────────────────────

def test_question_intent_without_artifact_still_emits_token(
    scripted_client, monkeypatch,
):
    """Sanity: R-5 must NOT penalise intents whose output_type is
    text.  Those intents can legitimately answer in prose."""
    _mock_pipeline(monkeypatch)
    scripted_client([
        {"intent": "question"},
        {
            "answer_text": "Duty cycle is 25%.",
            "artifact_type": "text",
            "artifact_payload": None,
            "citations": [{"page": 7, "section": "Specs"}],
            "confidence_band": "high",
            "safety_notes": [],
        },
    ])
    result = _call("What is the duty cycle?")

    assert not _errors(result)
    kinds = [e["type"] for e in result.events]
    assert "token" in kinds


def test_safety_intent_prose_answer_stays_on_token_path(
    scripted_client, monkeypatch,
):
    _mock_pipeline(monkeypatch)
    scripted_client([
        {"intent": "safety"},
        {
            "answer_text": "Wear PPE; beware of fumes.",
            "artifact_type": "text",
            "artifact_payload": None,
            "citations": [],
            "confidence_band": "high",
            "safety_notes": ["PPE required."],
        },
    ])
    result = _call("Safety tips please")

    assert not _errors(result)
    kinds = [e["type"] for e in result.events]
    assert "token" in kinds


# ── Helper coverage ───────────────────────────────────────────────────────

def test_is_empty_content_catches_every_empty_shape():
    from app.responder import _is_empty_content
    assert _is_empty_content(None) is True
    assert _is_empty_content("") is True
    assert _is_empty_content("   \n  ") is True
    assert _is_empty_content({}) is True
    # Populated shapes are not empty.
    assert _is_empty_content("ok") is False
    assert _is_empty_content({"a": 1}) is False


def test_artifact_failure_reason_mapping():
    from app.responder import _artifact_failure_reason
    assert _artifact_failure_reason(
        artifact_type="diagram_spatial", raw_artifact=None,
    ) == "payload_missing"
    assert _artifact_failure_reason(
        artifact_type="text", raw_artifact={"content": "x"},
    ) == "artifact_type_text_for_nontext_intent"
    assert _artifact_failure_reason(
        artifact_type="diagram_spatial", raw_artifact={},
    ) == "payload_empty_dict"
    assert _artifact_failure_reason(
        artifact_type="diagram_spatial", raw_artifact="",
    ) == "payload_empty_string"
    assert _artifact_failure_reason(
        artifact_type="diagram_spatial", raw_artifact={"foo": "bar"},
    ) == "normalise_returned_empty"
