"""R-4 — primary LLM retry policy.

One extra call_tool_use attempt when the first returns None or an
empty dict.  Composes with the existing diagram widen-retry so total
Claude calls per turn stay within policy:

  * non-diagram intents: ≤ 2 primary attempts, 0 widen.
  * diagram intent:      ≤ 2 primary attempts + up to 1 widen = 3.

The transient-failure class we're covering is ``None`` returns from
``claude.call_tool_use`` (the error handler returns None on any
exception) and empty ``{}`` (Claude answered without a tool_use
block).  Structured error shapes the model supports explicitly
(content filter, etc.) are not retried — that's out of scope.
"""

from __future__ import annotations

from typing import Any

import pytest

from app import claude as claude_mod


# ── Fake Claude client ─────────────────────────────────────────────────────

class _ScriptedClient:
    """Returns the next response from a scripted sequence.

    Used for retry tests so we can assert exactly how many times
    the responder called back into Claude.  When the script is
    exhausted, each subsequent call returns ``None`` (matches the
    real client's behaviour on HTTP 5xx).
    """

    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def tool_call(self, system: str, user: str, tool: dict, **kw: Any) -> Any:
        self.calls.append({
            "system": system,
            "user":   user,
            "tool":   tool.get("name"),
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

def _mock_retrieval(monkeypatch):
    """Short-circuit retrieve() so the test doesn't need Weaviate."""
    from app import retrieval as _r
    from app.retrieval import RetrievalResult

    # Phase C evidence-reroute: diagram-intent tests here need a
    # figure chunk to keep the intent intact.  Include both so the
    # same mock works whether the test exercises text or diagram paths.
    hits = [
        RetrievalResult(
            chunk_id="f1", chunk_type="figure", page_number=7,
            section_heading="Specs",
            text="Figure fig_7_1: Schematic placeholder for tests.",
            rrf_score=0.95, image_path=None,
            semantic_rank=1, lexical_rank=1,
        ),
        RetrievalResult(
            chunk_id="c1", chunk_type="text", page_number=7,
            section_heading="Specs", text="Duty cycle 25% at 200 A.",
            rrf_score=0.9, image_path=None,
            semantic_rank=2, lexical_rank=2,
        ),
    ]
    def _fake_retrieve(*args, **kwargs):  # signature-tolerant
        return list(hits)

    monkeypatch.setattr(_r, "retrieve", _fake_retrieve)
    # responder.py imports retrieve at module load; patch there too.
    import app.responder as _resp
    monkeypatch.setattr(_resp, "retrieve", _fake_retrieve)
    _mock_document_ready(monkeypatch)


def _mock_history(monkeypatch):
    """Neutralise load_history so we don't hit Postgres."""
    import app.responder as _resp
    monkeypatch.setattr(_resp, "load_history", lambda _sid: [])


def _mock_document_ready(monkeypatch):
    """R-2 adds a DB check before retrieval.  Stub it so unit tests
    don't need Postgres.  Every test using a fake document_id must
    call this too."""
    import app.responder as _resp
    monkeypatch.setattr(_resp, "_document_is_ready", lambda _doc_id: True)


def _valid_intent_response(intent: str = "question") -> dict:
    return {"intent": intent}


def _valid_responder_response() -> dict:
    return {
        "answer_text":      "The duty cycle at 200 A is 25%.",
        "citations":        [{"page": 7, "section": "Specs"}],
        "artifact_type":    "text",
        "artifact_payload": None,
        "confidence_band":  "high",
        "safety_notes":     [],
    }


def _valid_diagram_response(svg: str = "<svg viewBox='0 0 10 10'/>") -> dict:
    return {
        "answer_text":      "A simple diagram.",
        "citations":        [{"page": 7, "section": "Specs"}],
        "artifact_type":    "diagram_spatial",
        "artifact_payload": {"content": svg},
        "confidence_band":  "high",
    }


def _call_answer_turn(question: str = "Duty cycle at 200 A?"):
    from app.responder import answer_turn
    return answer_turn(
        question=question,
        session_id="s1",
        document_id="d1",
        history=[],
    )


# ── Happy path (no retry) ──────────────────────────────────────────────────

def test_primary_call_succeeds_first_try(scripted_client, monkeypatch):
    """Non-diagram intent: one intent call + one responder call = 2 total.
    No retry fires when the first response is usable."""
    _mock_retrieval(monkeypatch)
    _mock_history(monkeypatch)

    client = scripted_client([
        _valid_intent_response("question"),
        _valid_responder_response(),
    ])
    result = _call_answer_turn()

    assert result.response is not None
    assert result.response.answer_text.startswith("The duty cycle")
    # Count only the primary pipeline calls; suggest_next_steps runs
    # after the turn and isn't part of R-4's retry scope.
    primary = [c for c in client.calls if c["tool"] in
               ("classify_intent", "submit_response")]
    assert len(primary) == 2
    assert primary[0]["tool"] == "classify_intent"
    assert primary[1]["tool"] == "submit_response"


# ── R-4: primary retry on None ─────────────────────────────────────────────

def test_primary_retry_fires_on_none(scripted_client, monkeypatch):
    """First responder call returns None (e.g. API 5xx) → exactly one
    retry at the same budget → success on attempt 2."""
    _mock_retrieval(monkeypatch)
    _mock_history(monkeypatch)

    client = scripted_client([
        _valid_intent_response("question"),
        None,                          # primary fails
        _valid_responder_response(),   # retry succeeds
    ])
    result = _call_answer_turn()

    assert result.response is not None
    primary = [c for c in client.calls if c["tool"] in
               ("classify_intent", "submit_response")]
    # 1 intent + 2 responder attempts = 3 primary calls.
    assert len(primary) == 3
    # Both responder attempts used the same max_tokens (no widen).
    responder_calls = [c for c in primary if c["tool"] == "submit_response"]
    assert len(responder_calls) == 2
    assert responder_calls[0]["max_tokens"] == responder_calls[1]["max_tokens"]


def test_primary_retry_fires_on_empty_dict(scripted_client, monkeypatch):
    """Claude answered without a tool_use block → empty dict → same retry."""
    _mock_retrieval(monkeypatch)
    _mock_history(monkeypatch)

    client = scripted_client([
        _valid_intent_response("question"),
        {},                            # primary: no tool_use
        _valid_responder_response(),
    ])
    result = _call_answer_turn()

    assert result.response is not None
    primary = [c for c in client.calls if c["tool"] in
               ("classify_intent", "submit_response")]
    assert len(primary) == 3


def test_primary_retry_both_fail_serves_layer3_template(scripted_client, monkeypatch):
    """W-21 contract change: when both primary attempts fail, the
    responder serves a deterministic templated answer (Layer 3) so the
    user always sees a response.  Confidence is ``low``.  1 intent +
    2 responder attempts + suggest_next = 4 calls (the suggest call
    runs because we now HAVE a response to suggest follow-ups for)."""
    _mock_retrieval(monkeypatch)
    _mock_history(monkeypatch)

    client = scripted_client([
        _valid_intent_response("question"),
        None,
        None,
        # Suggest_next runs over the template — fake a response so the
        # turn flows cleanly to the end.
        {"suggestions": ["a", "b"]},
    ])
    result = _call_answer_turn()

    # Layer 3 produced a response — never None now.
    assert result.response is not None
    assert result.response.confidence_band == "low"
    # Templated apology copy is in the answer text.
    assert "couldn't fully process" in result.response.answer_text
    # No error event — the user got an answer, not silence.
    error_events = [e for e in result.events if e.get("type") == "error"]
    assert not error_events


def test_primary_retry_not_fired_when_first_usable(scripted_client, monkeypatch):
    """Regression: a dict with answer_text counts as usable even if
    other optional fields are empty.  No retry."""
    _mock_retrieval(monkeypatch)
    _mock_history(monkeypatch)

    client = scripted_client([
        _valid_intent_response("question"),
        {"answer_text": "Short answer.", "citations": []},
    ])
    result = _call_answer_turn()

    assert result.response is not None
    # 2 primary calls — no retry.
    primary = [c for c in client.calls if c["tool"] in
               ("classify_intent", "submit_response")]
    assert len(primary) == 2


# ── Composition with diagram widen-retry ───────────────────────────────────

def test_diagram_widen_fires_after_primary_retry(scripted_client, monkeypatch):
    """Diagram intent, primary call returns None, retry succeeds but
    drops artifact_payload → widen-retry kicks in.  Total: 1 intent +
    2 primary attempts + 1 widen = 4 calls."""
    _mock_retrieval(monkeypatch)
    _mock_history(monkeypatch)

    no_svg = {
        "answer_text":   "A diagram description.",
        "artifact_type": "diagram_spatial",
        "artifact_payload": None,
        "citations":     [{"page": 7, "section": "Specs"}],
        "confidence_band": "medium",
    }
    client = scripted_client([
        _valid_intent_response("diagram"),
        None,                         # primary fails
        no_svg,                       # retry succeeds but no SVG
        _valid_diagram_response(),    # widen produces SVG
    ])
    result = _call_answer_turn("Draw a diagram of safety hazards")

    assert result.response is not None
    assert result.response.artifact_payload is not None
    primary = [c for c in client.calls if c["tool"] in
               ("classify_intent", "submit_response")]
    # 1 intent + 2 primary attempts + 1 widen = 4 primary calls.
    assert len(primary) == 4
    responder_calls = [c for c in primary if c["tool"] == "submit_response"]
    assert len(responder_calls) == 3
    # The widen call used a larger budget than the primary retry.
    assert responder_calls[2]["max_tokens"] > responder_calls[0]["max_tokens"]


def test_diagram_widen_alone_still_works(scripted_client, monkeypatch):
    """Primary diagram call succeeds (dict truthy) but missing SVG →
    widen-retry only.  No R-4 primary retry.  Total: 1 intent + 1
    primary + 1 widen = 3 calls."""
    _mock_retrieval(monkeypatch)
    _mock_history(monkeypatch)

    no_svg = {
        "answer_text":   "desc",
        "artifact_type": "diagram_spatial",
        "artifact_payload": None,
        "citations":     [{"page": 7, "section": "Specs"}],
        "confidence_band": "medium",
    }
    client = scripted_client([
        _valid_intent_response("diagram"),
        no_svg,
        _valid_diagram_response(),
    ])
    result = _call_answer_turn("Draw a diagram")

    assert result.response is not None
    assert result.response.artifact_payload is not None
    primary = [c for c in client.calls if c["tool"] in
               ("classify_intent", "submit_response")]
    # 1 intent + 1 primary + 1 widen = 3 primary calls.
    assert len(primary) == 3


# ── Retry budget cap ───────────────────────────────────────────────────────

def test_retry_budget_caps_at_policy_limit(scripted_client, monkeypatch):
    """Defensive: a pathological client that always returns None must
    not loop unbounded.  W-21 raised the answer-guarantee bar — when
    primary attempts exhaust, Layer 3 serves a templated response — but
    the call budget itself stays bounded at 3 primary attempts."""
    _mock_retrieval(monkeypatch)
    _mock_history(monkeypatch)

    # 10 None responses — if the policy loops without a cap this would
    # keep calling until the list is exhausted.
    client = scripted_client([
        _valid_intent_response("question"),
        *([None] * 10),
    ])
    result = _call_answer_turn()

    # Layer 3 produced a templated answer — never None.
    assert result.response is not None
    assert result.response.confidence_band == "low"
    # Call budget capped: 1 intent + 2 responder = 3 primary calls.
    # (No memory tool registered in this fake-client fixture, so no
    # Layer 2 fires; we go straight from Layer 1 exhaustion → Layer 3.)
    primary = [c for c in client.calls if c["tool"] in
               ("classify_intent", "submit_response")]
    assert len(primary) == 3
