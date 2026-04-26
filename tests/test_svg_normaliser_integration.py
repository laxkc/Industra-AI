"""Responder × svg_normaliser integration tests.

Covers the wiring in ``app.responder``:
  * Malformed SVG from Claude → normaliser repairs → clean payload
    emitted, no ``error`` event.
  * Unrecoverable SVG → one retry with XML-escape hint in user
    message; retry succeeds → artifact emitted.
  * Both attempts fail → ``diagram_generation_failed`` error event
    with ``reason == "svg_malformed_unrecoverable"``.
"""

from __future__ import annotations

from typing import Any

import pytest

from app import claude as claude_mod, config as _cfg


# ── Fake client ────────────────────────────────────────────────────────────

class _ScriptedClient:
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
def scripted_client():
    installed: list[_ScriptedClient] = []

    def _install(responses: list[Any]) -> _ScriptedClient:
        c = _ScriptedClient(responses)
        claude_mod.set_client(c)
        installed.append(c)
        return c

    yield _install
    claude_mod.set_client(None)


@pytest.fixture(autouse=True)
def _enable_normaliser(monkeypatch):
    """The whole point of this suite is to exercise the flag-on path."""
    monkeypatch.setattr(_cfg, "SVG_NORMALISER_ENABLED", True)


def _mock_pipeline(monkeypatch):
    from app import retrieval as _r
    import app.responder as _resp
    from app.retrieval import RetrievalResult

    # Phase C evidence-reroute: diagram intent requires a figure/table
    # chunk; otherwise the reroute flips to question and this whole
    # SVG-normaliser suite never fires.
    hits = [
        RetrievalResult(
            chunk_id="f1", chunk_type="figure", page_number=7,
            section_heading="Controls",
            text="Figure fig_7_1: Front-panel diagram placeholder.",
            rrf_score=0.95, image_path=None,
            semantic_rank=1, lexical_rank=1,
        ),
        RetrievalResult(
            chunk_id="c1", chunk_type="text", page_number=7,
            section_heading="Controls",
            text="Front panel with LCD, control knob, power switch.",
            rrf_score=0.9, image_path=None,
            semantic_rank=2, lexical_rank=2,
        ),
    ]
    fake = lambda *a, **kw: list(hits)
    monkeypatch.setattr(_r, "retrieve", fake)
    monkeypatch.setattr(_resp, "retrieve", fake)
    monkeypatch.setattr(_resp, "load_history", lambda _sid: [])
    monkeypatch.setattr(_resp, "_document_is_ready", lambda _doc_id: True)


def _call(question: str = "Show me the front panel"):
    from app.responder import answer_turn
    return answer_turn(
        question=question, session_id="s1", document_id="d1", history=[],
    )


def _errors(result) -> list[dict]:
    return [e for e in result.events if e.get("type") == "error"]


def _artifacts(result) -> list[dict]:
    return [e for e in result.events if e.get("type") == "artifact"]


def _suggestions(result) -> list[dict]:
    return [e for e in result.events if e.get("type") == "suggestions"]


# ── Diagram payload builders ────────────────────────────────────────────────

# Bare-ampersand + bare-less-than — both Claude tics — in text nodes.
# Strict XML rejects; Tier 1 + Tier 3 together repair.
_MALFORMED_SVG = (
    "<svg viewBox='0 0 400 300' xmlns='http://www.w3.org/2000/svg'>"
    "<rect x='10' y='10' width='380' height='280' fill='none' stroke='#333'/>"
    "<line x1='0' y1='150' x2='400' y2='150' stroke='#333'/>"
    "<text x='200' y='50' text-anchor='middle'>HOUSING & STRUCTURE</text>"
    "<text x='200' y='200' text-anchor='middle'>voltage < 240V</text>"
    "</svg>"
)

# Total garbage — no Tier can save it.
_UNRECOVERABLE_SVG = "not an svg at all"

# Well-formed SVG — passes every tier clean.
_CLEAN_SVG = (
    "<svg viewBox='0 0 400 300' xmlns='http://www.w3.org/2000/svg'>"
    "<rect x='10' y='10' width='380' height='280' fill='none' stroke='#333'/>"
    "<line x1='0' y1='150' x2='400' y2='150' stroke='#333'/>"
    "<text x='200' y='100' text-anchor='middle'>Front Panel</text>"
    "<text x='200' y='200' text-anchor='middle'>Power Switch</text>"
    "</svg>"
)


def _diagram_response(svg: str) -> dict:
    return {
        "answer_text":   "Front panel diagram.",
        "artifact_type": "diagram_spatial",
        "artifact_payload": {"content": svg},
        "citations":     [{"page": 7, "section": "Controls"}],
        "confidence_band": "high",
    }


# ── Case 1 — malformed input gets silently repaired ────────────────────────

def test_malformed_svg_is_repaired_no_retry(scripted_client, monkeypatch):
    """Claude emits SVG with bare ``&`` + ``<`` in text.  Normaliser
    repairs Tier 1 + Tier 3, no retry fires, artifact emitted clean."""
    _mock_pipeline(monkeypatch)
    client = scripted_client([
        {"intent": "diagram"},
        _diagram_response(_MALFORMED_SVG),
        {"suggestions": ["a", "b"]},
    ])
    result = _call()

    # No error event — user sees the diagram.
    assert _errors(result) == []
    arts = _artifacts(result)
    assert len(arts) == 1
    cleaned = arts[0]["payload"]["artifact"]["content"]
    # The cleaned SVG must parse strictly + keep both text labels.
    import xml.etree.ElementTree as ET
    root = ET.fromstring(cleaned)
    texts = [e.text for e in root.iter() if e.tag.endswith("text")]
    assert any("HOUSING" in (t or "") for t in texts)
    assert any("voltage" in (t or "") for t in texts)

    # Exactly 3 Claude calls: intent + responder + suggest.  No retry.
    responder_calls = [c for c in client.calls if c["tool"] == "submit_response"]
    assert len(responder_calls) == 1


# ── Case 2 — unrecoverable, but retry-with-hint succeeds ───────────────────

def test_unrecoverable_triggers_retry_with_hint_then_succeeds(
    scripted_client, monkeypatch,
):
    """First SVG is gibberish → normaliser unrecoverable → responder
    fires a retry with an XML-escape hint appended to the user
    message → retry returns a clean SVG → artifact emitted."""
    _mock_pipeline(monkeypatch)
    client = scripted_client([
        {"intent": "diagram"},
        _diagram_response(_UNRECOVERABLE_SVG),  # primary
        _diagram_response(_CLEAN_SVG),          # retry-with-hint
        {"suggestions": ["a", "b"]},
    ])
    result = _call()

    assert _errors(result) == []
    arts = _artifacts(result)
    assert len(arts) == 1

    # Two submit_diagram calls total — primary + hint-retry.
    responder_calls = [c for c in client.calls if c["tool"] == "submit_response"]
    assert len(responder_calls) == 2

    # The hint retry's user message must mention the XML-escape rule —
    # that's how Claude knows what to fix.
    hint_call = responder_calls[1]
    user_msg = hint_call["user"]
    assert "&amp;" in user_msg
    assert "XML validation" in user_msg


# ── Case 3 — retry-with-hint still fails → structured error ───────────────

def test_repeated_malformation_degrades_to_template(
    scripted_client, monkeypatch,
):
    """Primary + retry both emit unrecoverable SVG.  R-5 routes to
    the Layer-3 templated fallback instead of emitting a fatal error."""
    _mock_pipeline(monkeypatch)
    scripted_client([
        {"intent": "diagram"},
        _diagram_response(_UNRECOVERABLE_SVG),  # primary
        _diagram_response(_UNRECOVERABLE_SVG),  # retry-with-hint also fails
    ])
    result = _call()

    assert not _errors(result), "R-5 must degrade to template, not emit error"
    assert result.layer_used == "template"
    assert result.response is not None
    assert result.response.confidence_band == "low"
    # No artifact event — the silent downgrade is still blocked.
    assert _artifacts(result) == []


# ── Flag-off regression ────────────────────────────────────────────────────

def test_flag_off_preserves_legacy_behaviour(scripted_client, monkeypatch):
    """With ``SVG_NORMALISER_ENABLED=0`` the normaliser is skipped
    entirely — malformed SVG passes straight through to the
    frontend (legacy behaviour).  This test guards against the
    normaliser firing unconditionally."""
    monkeypatch.setattr(_cfg, "SVG_NORMALISER_ENABLED", False)
    _mock_pipeline(monkeypatch)
    client = scripted_client([
        {"intent": "diagram"},
        _diagram_response(_MALFORMED_SVG),
        {"suggestions": ["a", "b"]},
    ])
    _call()

    # Only one submit_diagram call — no normaliser retry fired.
    responder_calls = [c for c in client.calls if c["tool"] == "submit_response"]
    assert len(responder_calls) == 1

    # User message must NOT contain the XML-escape hint.
    assert all("XML validation" not in c["user"] for c in responder_calls)
