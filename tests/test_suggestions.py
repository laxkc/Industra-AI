"""R-8 — context-aware suggestions.

Pre-R-8 the suggestion skill saw only ``answer_text`` and emitted
generic follow-ups ("learn more", "try again").  R-8 builds a
``SuggestionContext`` with intent + artifact_type + pages_cited +
top_section and passes the rendered block to the skill, so the
emitted suggestions can reflect what the user actually received.

Tests cover:
  * ``SuggestionContext.render`` — deterministic text shape.
  * ``_suggest_next(ctx)`` passes the rendered context to Claude.
  * ``_suggest_next(str)`` still accepts a raw answer_text for
    backwards compat.
  * integration: the responder builds a context from the turn's
    fields and hands it to ``_suggest_next``.
"""

from __future__ import annotations

from typing import Any

import pytest

from app import claude as claude_mod
from app.responder import (
    SuggestionContext,
    _suggest_next,
    _suggest_next_from_text_only,
)


# ── Fake client ────────────────────────────────────────────────────────────

class _CapturingClient:
    """Returns a scripted response AND captures the user prompt so
    tests can assert on what the skill saw."""

    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def tool_call(self, system, user, tool, **kw):
        self.calls.append({
            "tool": tool.get("name"),
            "user": user,
            "max_tokens": kw.get("max_tokens"),
        })
        if self._responses:
            return self._responses.pop(0)
        return None


@pytest.fixture
def capturing_client():
    installed: list[_CapturingClient] = []

    def _install(responses: list[Any]) -> _CapturingClient:
        c = _CapturingClient(responses)
        claude_mod.set_client(c)
        installed.append(c)
        return c

    yield _install
    claude_mod.set_client(None)


# ── SuggestionContext.render ──────────────────────────────────────────────

def test_context_render_includes_all_required_fields():
    ctx = SuggestionContext(
        question="What's the duty cycle?",
        answer_text="Duty cycle at 200 A is 25%.",
        intent="question",
        artifact_type="calculator",
        pages_cited=[7, 8],
        top_section="Specifications",
    )
    out = ctx.render()
    for needle in (
        "QUESTION: What's the duty cycle?",
        "INTENT: question",
        "ARTIFACT_TYPE: calculator",
        "TOP_SECTION: Specifications",
        "PAGES_CITED: 7, 8",
        "ANSWER:\nDuty cycle at 200 A is 25%.",
    ):
        assert needle in out, f"missing {needle!r} in render:\n{out}"


def test_context_render_skips_optional_fields_when_empty():
    """No pages cited, no top section → those lines don't appear
    and the render stays compact."""
    ctx = SuggestionContext(
        question="Q?",
        answer_text="A.",
        intent="question",
        artifact_type="text",
    )
    out = ctx.render()
    assert "PAGES_CITED" not in out
    assert "TOP_SECTION" not in out
    # Always-on lines remain.
    assert "INTENT: question" in out
    assert "ARTIFACT_TYPE: text" in out


def test_context_render_is_deterministic():
    """Same input → byte-identical output across runs.  Property-
    level: order doesn't shift, whitespace is stable."""
    ctx = SuggestionContext(
        question="Q", answer_text="A",
        intent="setup", artifact_type="text",
        pages_cited=[1, 2, 3], top_section="Specs",
    )
    assert ctx.render() == ctx.render()


# ── _suggest_next with SuggestionContext ───────────────────────────────────

def test_suggest_next_passes_rendered_context_to_claude(capturing_client):
    client = capturing_client([{
        "suggestions": [
            "Compare duty cycle at 120 V vs 240 V",
            "Show the duty-cycle chart",
        ],
    }])
    ctx = SuggestionContext(
        question="Duty cycle at 200 A?",
        answer_text="Duty cycle at 200 A is 25%.",
        intent="question",
        artifact_type="calculator",
        pages_cited=[7],
        top_section="Specs",
    )
    suggestions = _suggest_next(ctx)
    assert suggestions == [
        "Compare duty cycle at 120 V vs 240 V",
        "Show the duty-cycle chart",
    ]
    # The skill saw the structured block, not just the answer.
    assert client.calls[0]["user"].startswith("QUESTION: ")
    assert "INTENT: question" in client.calls[0]["user"]
    assert "ARTIFACT_TYPE: calculator" in client.calls[0]["user"]


def test_suggest_next_returns_empty_on_none_response(capturing_client):
    capturing_client([None])
    ctx = SuggestionContext(
        question="Q?", answer_text="A",
        intent="question", artifact_type="text",
    )
    assert _suggest_next(ctx) == []


def test_suggest_next_filters_empty_strings(capturing_client):
    """Schema says minItems=2 but defensive: if Claude returns an
    empty string mixed with real items, drop the empties."""
    capturing_client([{
        "suggestions": ["", "First real suggestion", ""],
    }])
    ctx = SuggestionContext(
        question="Q?", answer_text="A",
        intent="question", artifact_type="text",
    )
    out = _suggest_next(ctx)
    assert out == ["First real suggestion"]


# ── Backwards compat: raw string input ────────────────────────────────────

def test_suggest_next_accepts_raw_answer_string(capturing_client):
    """Pre-R-8 callers still pass answer_text directly.  The new
    dispatcher routes string arguments to
    :func:`_suggest_next_from_text_only` so they keep working."""
    client = capturing_client([{"suggestions": ["a", "b"]}])
    out = _suggest_next("Duty cycle at 200 A is 25%.")
    assert out == ["a", "b"]
    # Legacy path sends the raw answer, not a structured block.
    assert client.calls[0]["user"] == "Duty cycle at 200 A is 25%."


def test_suggest_next_from_text_only_still_works(capturing_client):
    """The legacy helper is exported as a stable fallback; old
    tests that import it by name keep working."""
    capturing_client([{"suggestions": ["a", "b", "c"]}])
    out = _suggest_next_from_text_only("answer text")
    assert out == ["a", "b", "c"]


# ── Responder integration ─────────────────────────────────────────────────

def _mock_pipeline(monkeypatch, hits):
    from app import retrieval as _r
    import app.responder as _resp
    fake = lambda *a, **kw: list(hits)
    monkeypatch.setattr(_r, "retrieve", fake)
    monkeypatch.setattr(_resp, "retrieve", fake)
    monkeypatch.setattr(_resp, "load_history", lambda _sid: [])
    monkeypatch.setattr(_resp, "_document_is_ready", lambda _doc_id: True)


def _build_hit(page: int, section: str, text: str):
    from app.retrieval import RetrievalResult
    return RetrievalResult(
        chunk_id=f"c{page}", chunk_type="text", page_number=page,
        section_heading=section, text=text, rrf_score=0.9,
        image_path=None, semantic_rank=1, lexical_rank=1,
    )


def test_answer_turn_builds_context_with_intent_and_top_section(
    capturing_client, monkeypatch,
):
    """End-to-end: the responder assembles a SuggestionContext from
    the turn's own fields and hands it to _suggest_next."""
    _mock_pipeline(monkeypatch, [
        _build_hit(7, "Specifications", "Duty cycle 25% at 200 A."),
    ])
    client = capturing_client([
        # intent
        {"intent": "question"},
        # responder answer
        {
            "answer_text": "Duty cycle at 200 A is 25%.",
            "artifact_type": "text",
            "artifact_payload": None,
            "citations": [{"page": 7, "section": "Specifications"}],
            "confidence_band": "high",
            "safety_notes": [],
        },
        # suggest_next
        {
            "suggestions": [
                "Compare at 120 V vs 240 V",
                "Explain why duty cycle drops at higher amps",
            ],
        },
    ])

    from app.responder import answer_turn
    result = answer_turn(
        question="What is the duty cycle at 200 A?",
        session_id="s1", document_id="d1", history=[],
    )
    assert result.response is not None

    # Find the suggest_next_steps call and inspect the user prompt.
    suggest_calls = [c for c in client.calls if c["tool"] == "suggest_next_steps"]
    assert len(suggest_calls) == 1
    prompt = suggest_calls[0]["user"]
    assert "INTENT: question" in prompt
    assert "ARTIFACT_TYPE: text" in prompt
    assert "TOP_SECTION: Specifications" in prompt
    assert "PAGES_CITED: 7" in prompt
    assert "What is the duty cycle at 200 A?" in prompt

    # Suggestions event fired with the context-aware output.
    sugg_ev = next(e for e in result.events if e["type"] == "suggestions")
    assert sugg_ev["payload"]["items"] == [
        "Compare at 120 V vs 240 V",
        "Explain why duty cycle drops at higher amps",
    ]


def test_answer_turn_uses_diagram_artifact_type_in_context(
    capturing_client, monkeypatch,
):
    """Diagram intent with a successful SVG → the suggest_next
    context reflects that, so the skill can propose
    diagram-specific follow-ups."""
    # Phase C evidence-reroute: diagram stays diagram only when a
    # figure/table chunk is in retrieval.
    from app.retrieval import RetrievalResult
    _mock_pipeline(monkeypatch, [
        RetrievalResult(
            chunk_id="f1", chunk_type="figure", page_number=22,
            section_heading="Basic Wire Welding Technique",
            text="Figure fig_22_1: push-angle diagram.",
            rrf_score=0.95, image_path=None,
            semantic_rank=1, lexical_rank=1,
        ),
        _build_hit(22, "Basic Wire Welding Technique", "Push angle 0-15°."),
    ])
    client = capturing_client([
        {"intent": "diagram"},
        {
            "answer_text": "A diagram of MIG gun push angle.",
            "artifact_type": "diagram_spatial",
            "artifact_payload": {"content": "<svg viewBox='0 0 10 10'/>"},
            "citations": [{"page": 22, "section": "Basic Wire Welding Technique"}],
            "confidence_band": "high",
        },
        {
            "suggestions": ["Draw the side view", "Add labels to each socket"],
        },
    ])

    from app.responder import answer_turn
    answer_turn(
        question="Draw the push angle",
        session_id="s1", document_id="d1", history=[],
    )
    suggest_calls = [c for c in client.calls if c["tool"] == "suggest_next_steps"]
    assert len(suggest_calls) == 1
    prompt = suggest_calls[0]["user"]
    assert "INTENT: diagram" in prompt
    # Context reflects the produced artifact, not "text".
    assert "ARTIFACT_TYPE: diagram_spatial" in prompt
