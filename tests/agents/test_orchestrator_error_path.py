"""Phase R-3 regression — the fallback_response never reaches the
verifier → accept → TOKEN path.  When the responder returns the
canned fallback, the orchestrator emits EventType.ERROR and the UI
sees an error event instead of the paragraph + Medium-confidence
badge.
"""

from __future__ import annotations

import pytest

from app.agents import orchestrator as _orch
from app.agents import responder as _responder
from app.schemas.agent import EventType, fallback_response


@pytest.fixture
def non_thin_retrieve(monkeypatch):
    """Provide enough strong chunks that ``Evidence.is_thin()`` returns
    False so the orchestrator always reaches the responder stage.
    Mirrors the production failing case (10 chunks, 0 data hits)."""
    from app.services.retrieval.types import RetrievalResult
    import app.services.retrieval.hybrid as hybrid

    default = [
        RetrievalResult(
            chunk_id=f"c{i}", chunk_type="text", page_number=10 + i,
            section_heading="Setup",
            text=f"chunk {i} about setup procedures",
            image_path=None, rrf_score=0.15, semantic_rank=i, lexical_rank=None,
        )
        for i in range(5)
    ]
    monkeypatch.setattr(hybrid, "retrieve", lambda **kw: list(default))
    return default


def _fallback_stub_factory(reason: str):
    """Build a responder.respond replacement that returns fallback_response."""
    def _stub(plan, evidence, *, hint=None):
        return fallback_response(
            citations=[], reason=reason,
        )
    return _stub


def test_fallback_emits_error_event_not_token(non_thin_retrieve, monkeypatch):
    """When the responder returns the fallback (any reason), the
    orchestrator emits EventType.ERROR + DONE and skips the verifier
    entirely — no *answer* TOKEN, no VERDICT.

    Phase W-4 nuance: setup.flowchart plans declare
    ``requires_reasoning=true``, so the reasoning stage now always
    emits a ``TOKEN(stage="reasoning")`` event (possibly with a
    skipped_reason).  That TOKEN is *not* the answer token — the
    assertion filters on ``payload.stage`` to exclude it.
    """
    monkeypatch.setattr(
        _responder, "respond",
        _fallback_stub_factory("responder_max_tokens"),
    )

    result = _orch.run_turn(
        "Give me a step-by-step flowchart for setting up the welder.",
        document_id="d",
    )

    types_ = [e.type for e in result.events]
    assert EventType.ERROR in types_
    # Any TOKEN event on this path must be the reasoning stage, not
    # the answer.  Answer tokens never carry ``stage="reasoning"``.
    answer_tokens = [
        e for e in result.events
        if e.type == EventType.TOKEN and e.payload.get("stage") != "reasoning"
    ]
    assert answer_tokens == []
    assert EventType.VERDICT not in types_
    # Done is still terminal.
    assert types_[-1] == EventType.DONE
    # Response is None so downstream persistence writes an error-turn row.
    assert result.response is None


def test_fallback_error_carries_reason_and_is_retryable(non_thin_retrieve, monkeypatch):
    """The error payload's ``message`` encodes the reason code so the
    UI can render something specific (llm_unavailable:responder_max_tokens)."""
    monkeypatch.setattr(
        _responder, "respond",
        _fallback_stub_factory("responder_max_tokens"),
    )

    result = _orch.run_turn(
        "Give me a step-by-step flowchart for setting up the welder.",
        document_id="d",
    )
    err = next(e for e in result.events if e.type == EventType.ERROR)
    assert err.payload.get("message") == "llm_unavailable:responder_max_tokens"
    assert err.payload.get("retryable") is True
    assert err.payload.get("code") == "llm_unavailable"
    assert err.payload.get("reason") == "responder_max_tokens"


def test_non_fallback_response_still_goes_through_verifier(fake_retrieve, fake_llm):
    """Regression guard: a normal response (skill_used != "fallback")
    must NOT be intercepted by the new error path."""
    fake_llm({
        "answer_text": "Plain text answer.",
        "citations": [{"page": 7, "section": "s"}],
        "artifact_payload": None,
        "confidence_band": "medium",
    })
    result = _orch.run_turn("What is the MIG duty cycle at 200 A on 240 VAC?", document_id="d")
    types_ = [e.type for e in result.events]
    # Normal happy path emits TOKEN (or ARTIFACT), VERDICT, DONE.
    assert EventType.ERROR not in types_
    assert EventType.TOKEN in types_ or EventType.ARTIFACT in types_
    assert result.response is not None
    assert result.response.skill_used != "fallback"


def test_fallback_with_api_error_reason_matches_tag(non_thin_retrieve, monkeypatch):
    monkeypatch.setattr(
        _responder, "respond",
        _fallback_stub_factory("responder_api_error"),
    )
    result = _orch.run_turn(
        "Give me a step-by-step flowchart for setting up the welder.",
        document_id="d",
    )
    err = next(e for e in result.events if e.type == EventType.ERROR)
    assert err.payload["reason"] == "responder_api_error"
    assert err.payload["message"] == "llm_unavailable:responder_api_error"
