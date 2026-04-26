"""R-5 — strict artifact-intent contract (template-degradation path).

When the planner's intent maps to a non-text output type but the
responder comes back without a valid artifact, the turn degrades to
the Layer-3 templated fallback (retrieval bullets + apology + low
confidence) instead of silently downgrading to a prose ``token`` OR
emitting a fatal ``error`` event.  Pre-Fix-A the turn emitted an
``error`` + ``done`` terminus and the UI rendered "Answer not
received"; now the user always gets SOMETHING back.

The warning log still records the downgrade reason
(``payload_missing``, ``artifact_type_text_for_nontext_intent``, etc.)
for ops dashboards.  The ``agent_source`` column flips to
``responder_template`` so downstream analytics can still separate
template-served answers from native responder output.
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

    # Phase C evidence-reroute: diagram intent only stays diagram when
    # a ``figure`` or ``table`` chunk appears in retrieval. Without one
    # the reroute would flip to ``question``, bypassing the R-5 gate we
    # want to test here.
    hits = [
        RetrievalResult(
            chunk_id="c0", chunk_type="figure", page_number=7,
            section_heading="Specs",
            text="Figure fig_7_1: Schematic of the welder front panel.",
            rrf_score=0.95, image_path=None,
            semantic_rank=1, lexical_rank=1,
        ),
        RetrievalResult(
            chunk_id="c1", chunk_type="text", page_number=7,
            section_heading="Specs", text="Stick angle: 15 degrees.",
            rrf_score=0.9, image_path=None,
            semantic_rank=2, lexical_rank=2,
        ),
    ]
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

def test_diagram_intent_missing_payload_degrades_to_template(scripted_client, monkeypatch):
    """Claude classified the intent as diagram, then omitted
    artifact_payload entirely (the live Haiku truncation bug).
    The turn must NOT emit a fatal error — it must degrade to the
    templated fallback so the user still sees an answer."""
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
        # Primary retry + widen-retry also fail.  Three identical
        # responses exhaust the primary path.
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

    # No fatal error event — degraded to template instead.
    assert not _errors(result), (
        "R-5 rejections must degrade to the template, not emit error"
    )
    assert result.layer_used == "template"
    # Response is non-None with a text body + low confidence.
    assert result.response is not None
    assert result.response.confidence_band == "low"
    assert result.response.answer_text  # non-empty
    # A ``done`` event still closes the stream.
    kinds = [e["type"] for e in result.events]
    assert "done" in kinds


# ── Diagram: artifact_type downgraded to text ──────────────────────────────

def test_diagram_intent_artifact_type_text_degrades_to_template(
    scripted_client, monkeypatch,
):
    """Claude refused to produce SVG, returned artifact_type='text'
    with no grounding-refusal phrasing — treated as a silent downgrade
    and routed to the template fallback."""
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

    assert not _errors(result)
    assert result.layer_used == "template"
    assert result.response is not None
    assert result.response.confidence_band == "low"


# ── Diagram: payload is an empty dict ──────────────────────────────────────

def test_diagram_intent_empty_dict_degrades_to_template(scripted_client, monkeypatch):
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

    assert not _errors(result)
    assert result.layer_used == "template"
    assert result.response is not None
    assert result.response.confidence_band == "low"


# ── Diagram: wrapper with empty content ───────────────────────────────────

def test_diagram_intent_wrapper_with_empty_content_degrades_to_template(
    scripted_client, monkeypatch,
):
    """``{"content": ""}`` is structurally non-empty but the value
    is blank — R-5's ``_is_empty_content`` catches this and routes
    to the template."""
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

    assert not _errors(result)
    assert result.layer_used == "template"
    assert result.response is not None


# ── Phase A — soft-accept text for artifact intents ─────────────────────

def _mock_pipeline_with_tables(monkeypatch):
    """Variant of _mock_pipeline that includes a ``table_settings`` hit
    so Phase C keeps the configurator/calculator intent intact and the
    soft-accept test can exercise the R-5 path."""
    from app import retrieval as _r
    import app.responder as _resp
    from app.retrieval import RetrievalResult

    hits = [
        RetrievalResult(
            chunk_id="t1", chunk_type="table_settings", page_number=18,
            section_heading="Basic Wire Welding",
            text="MIG settings: voltage/wire speed by amperage.",
            rrf_score=0.95, image_path=None,
            semantic_rank=1, lexical_rank=1,
        ),
        RetrievalResult(
            chunk_id="c1", chunk_type="text", page_number=20,
            section_heading="Polarity",
            text="DCEP for flux-core on steel; DCEN for TIG.",
            rrf_score=0.8, image_path=None,
            semantic_rank=2, lexical_rank=2,
        ),
    ]
    fake = lambda *a, **kw: list(hits)
    monkeypatch.setattr(_r, "retrieve", fake)
    monkeypatch.setattr(_resp, "retrieve", fake)
    monkeypatch.setattr(_resp, "load_history", lambda _sid: [])
    monkeypatch.setattr(_resp, "_document_is_ready", lambda _doc_id: True)


def test_soft_accept_text_with_citations_for_configurator(
    scripted_client, monkeypatch,
):
    """Phase A: when Claude emits ``artifact_type="text"`` for a
    configurator intent AND the answer is substantive (>= 150 chars)
    with at least one citation, the response is accepted as a valid
    degraded text answer.  Claude's OWN content survives — R-5 does
    NOT route to the template."""
    _mock_pipeline_with_tables(monkeypatch)
    scripted_client([
        {"intent": "configurator"},
        {
            "answer_text": (
                "The manual doesn't group settings by exact thickness, "
                "but for MIG on mild steel at roughly 1/4 inch the "
                "duty-cycle curve on page 18 shows 140 A at 60% duty "
                "cycle and the polarity notes on page 20 recommend "
                "DCEP.  TIG on the same stock (page 31) uses DCEN with "
                "a torch angle of 10 to 20 degrees."
            ),
            "artifact_type": "text",
            "artifact_payload": None,
            "citations": [
                {"page": 18, "section": "Basic Wire Welding"},
                {"page": 20, "section": "Polarity"},
                {"page": 31, "section": "TIG Welding Operation"},
            ],
            "confidence_band": "medium",
        },
    ])
    result = _call("Pick settings for MIG, mild steel, 1/4 inch")

    assert not _errors(result)
    # Soft-accept path stamped on the result.
    assert result.layer_used == "text_degraded"
    assert result.response is not None
    # Confidence downgraded to low on the degraded path.
    assert result.response.confidence_band == "low"
    # The user sees Claude's own explanation, not generic template bullets.
    assert "MIG on mild steel" in result.response.answer_text
    # Citations survived.
    assert len(result.response.citations) == 3


def test_short_text_without_citations_falls_to_template(
    scripted_client, monkeypatch,
):
    """Phase A: short or citation-less text for an artifact intent
    still routes to the templated fallback — the soft-accept gate
    only opens for substantive answers."""
    _mock_pipeline_with_tables(monkeypatch)
    scripted_client([
        {"intent": "configurator"},
        {
            "answer_text": "Sorry, can't help.",  # too short + no cites
            "artifact_type": "text",
            "artifact_payload": None,
            "citations": [],
            "confidence_band": "low",
        },
        # Primary retry also useless.
        {
            "answer_text": "Nope.",
            "artifact_type": "text",
            "artifact_payload": None,
            "citations": [],
            "confidence_band": "low",
        },
    ])
    result = _call("Pick settings for MIG, mild steel, 1/4 inch")

    assert not _errors(result)
    # Template fired — the soft gate rejected the thin text.
    assert result.layer_used == "template"
    assert result.response is not None
    assert result.response.confidence_band == "low"


def test_hard_refusal_text_accepted_for_artifact(
    scripted_client, monkeypatch,
):
    """Phase A: when Claude emits an explicit hard refusal ("I cannot
    help with this") for an artifact intent, accept it as a valid
    low-confidence text answer rather than replacing with the template.
    Claude's explicit "I can't" reads clearer than template bullets."""
    _mock_pipeline_with_tables(monkeypatch)
    scripted_client([
        {"intent": "configurator"},
        {
            "answer_text": (
                "I cannot help with this request — the manual I was "
                "given doesn't contain welder settings indexed by "
                "material thickness, only a duty-cycle curve on page 18."
            ),
            "artifact_type": "text",
            "artifact_payload": None,
            "citations": [{"page": 18, "section": "Duty Cycle"}],
            "confidence_band": "low",
        },
    ])
    result = _call("Pick settings for MIG")

    assert not _errors(result)
    assert result.layer_used == "text_degraded"
    assert result.response is not None
    assert "I cannot help" in result.response.answer_text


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
