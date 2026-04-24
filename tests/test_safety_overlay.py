"""R-7 — safety overlay.

Setup + troubleshooting turns get a post-responder text scan over
the retrieved chunks that appends safety-tagged content to
``Response.safety_notes``.  Pre-R-7 only the ``safety`` intent
surfaced safety notes — setup queries like "how do I MIG weld
mild steel" returned voltage + wire-feed speed with nothing about
fumes, shock, or PPE.

Flag-gated (``SAFETY_OVERLAY_ENABLED``).  Default on; flipping to
off in ``.env`` restores pre-R-7 silence.
"""

from __future__ import annotations

from typing import Any

import pytest

from app import claude as claude_mod
from app.responder import _overlay_safety
from app.retrieval import RetrievalResult


# ── Unit tests for the extractor ───────────────────────────────────────────

def _hit(page: int, section: str, text: str, score: float = 0.5) -> RetrievalResult:
    return RetrievalResult(
        chunk_id=f"c{page}", chunk_type="text", page_number=page,
        section_heading=section, text=text, rrf_score=score,
        image_path=None, semantic_rank=1, lexical_rank=1,
    )


def test_overlay_empty_on_empty_input():
    assert _overlay_safety([]) == []


def test_overlay_matches_safety_section_heading():
    h = _hit(3, "Safety Warnings", "Always wear PPE before welding.")
    notes = _overlay_safety([h])
    assert len(notes) == 1
    assert "PPE" in notes[0]


@pytest.mark.parametrize("section", [
    "Safety",
    "PPE & Protective Gear",
    "Hazards and Warnings",
    "Caution Notices",
])
def test_overlay_matches_multiple_section_hint_variants(section: str):
    h = _hit(2, section, "Do not operate without proper ventilation.")
    assert _overlay_safety([h]) != []


def test_overlay_matches_keyword_density_when_section_is_bland():
    """Section heading says "Setup" but the text carries two+
    safety keywords → still extracted."""
    h = _hit(5, "Setup", "Warning: arc flash and fume hazard if ventilation fails.")
    notes = _overlay_safety([h])
    assert notes, "expected keyword-density match"


def test_overlay_ignores_single_keyword_chunks():
    """One casual mention of ``burn`` isn't enough — every welding
    section uses the word.  Needs ≥ 2 keywords."""
    h = _hit(5, "Setup", "If the tip gets hot enough to burn you, let it cool.")
    assert _overlay_safety([h]) == []


def test_overlay_caps_notes_at_three():
    """More qualifying chunks than the cap → only first three land."""
    hits = [
        _hit(i, "Safety", f"Warning line number {i}. Something about danger.")
        for i in range(10)
    ]
    notes = _overlay_safety(hits)
    assert len(notes) == 3


def test_overlay_dedupes_identical_openings():
    """Two chunks whose first line is the same warning → one note."""
    body = "Warning: always wear PPE.  [paragraph of different content A/B]"
    h1 = _hit(1, "Safety", body)
    h2 = _hit(2, "Hazards", body)
    notes = _overlay_safety([h1, h2])
    assert len(notes) == 1


def test_overlay_truncates_long_lines():
    """Very long line → capped at 200 chars with an ellipsis.  Keeps
    UI warning cards readable."""
    long = "Warning: " + ("x" * 400)
    h = _hit(3, "Safety", long)
    notes = _overlay_safety([h])
    assert len(notes) == 1
    assert len(notes[0]) <= 200
    assert notes[0].endswith("…")


def test_overlay_skips_very_short_lines():
    """Section hint fires but the text is a one-word fragment — skip
    it; nothing actionable to surface."""
    h = _hit(3, "Safety", "OK")
    assert _overlay_safety([h]) == []


# ── Integration with answer_turn ───────────────────────────────────────────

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


def _mock_pipeline(monkeypatch, hits: list[RetrievalResult]):
    from app import retrieval as _r
    import app.responder as _resp
    fake = lambda *a, **kw: list(hits)
    monkeypatch.setattr(_r, "retrieve", fake)
    monkeypatch.setattr(_resp, "retrieve", fake)
    monkeypatch.setattr(_resp, "load_history", lambda _sid: [])
    monkeypatch.setattr(_resp, "_document_is_ready", lambda _doc_id: True)


def _call(question: str):
    from app.responder import answer_turn
    return answer_turn(
        question=question, session_id="s1", document_id="d1", history=[],
    )


def test_setup_intent_gets_overlay_notes_appended(scripted_client, monkeypatch):
    """Setup turn + retrieval includes a safety-tagged chunk →
    Response.safety_notes contains the overlay note even though
    Claude's own safety_notes list was empty."""
    hits = [
        _hit(7, "Settings", "Use 200 A at 25% duty cycle for 1/8\" steel.",
             score=0.9),
        _hit(3, "Safety Warnings", "Warning: always use PPE and ventilate the area.",
             score=0.5),
    ]
    _mock_pipeline(monkeypatch, hits)
    scripted_client([
        {"intent": "setup"},
        {
            "answer_text": "200 A, 25% duty cycle.",
            "artifact_type": "text",
            "artifact_payload": None,
            "citations": [{"page": 7, "section": "Settings"}],
            "confidence_band": "high",
            "safety_notes": [],     # Claude omitted — overlay must fill.
        },
    ])
    result = _call("How do I set up for 1/8 inch mild steel MIG?")

    assert result.response is not None
    notes = result.response.safety_notes
    assert notes, "overlay should have appended at least one safety note"
    assert any("PPE" in n for n in notes)

    # The token event surfaces the same notes for the frontend.
    token_ev = next(e for e in result.events if e["type"] == "token")
    assert token_ev["payload"]["safety_notes"] == notes


def test_troubleshooting_intent_also_gets_overlay(scripted_client, monkeypatch):
    hits = [
        _hit(8, "Troubleshooting", "Check the wire feed roller if porosity appears."),
        _hit(4, "Hazards", "Danger: disconnect power before internal inspection."),
    ]
    _mock_pipeline(monkeypatch, hits)
    scripted_client([
        {"intent": "troubleshooting"},
        {
            "answer_text": "Inspect the feed roller.",
            "artifact_type": "text",
            "artifact_payload": None,
            "citations": [],
            "confidence_band": "medium",
            "safety_notes": [],
        },
    ])
    result = _call("Porosity in my welds?")

    notes = result.response.safety_notes
    assert notes
    assert any("disconnect" in n.lower() for n in notes)


def test_question_intent_skips_overlay(scripted_client, monkeypatch):
    """Questions about specs / duty cycle / behaviour are not the
    overlay's scope — Claude's own safety_notes list rules there."""
    hits = [
        _hit(3, "Safety", "Warning: always wear PPE.  Danger of arc flash."),
    ]
    _mock_pipeline(monkeypatch, hits)
    scripted_client([
        {"intent": "question"},
        {
            "answer_text": "Duty cycle is 25%.",
            "artifact_type": "text",
            "artifact_payload": None,
            "citations": [],
            "confidence_band": "high",
            "safety_notes": [],   # Claude's own — empty.
        },
    ])
    result = _call("What's the duty cycle?")
    # Overlay did NOT run → safety_notes stays empty.
    assert result.response.safety_notes == []


def test_claude_safety_notes_preserved_and_overlay_appended(
    scripted_client, monkeypatch,
):
    """Claude provided its own safety notes + overlay finds extra.
    Both lists merge, overlay entries dedup against Claude's."""
    hits = [
        _hit(3, "Safety", "Warning: ventilate the work area before welding."),
        _hit(4, "Hazards", "Danger: arc flash injuries are permanent.  Use shade 10 lens."),
    ]
    _mock_pipeline(monkeypatch, hits)
    scripted_client([
        {"intent": "setup"},
        {
            "answer_text": "Use 240 V input.",
            "artifact_type": "text",
            "artifact_payload": None,
            "citations": [],
            "confidence_band": "high",
            # Claude already gave one note.
            "safety_notes": ["Wear a minimum shade 10 welding helmet."],
        },
    ])
    result = _call("How do I set up for 240 V?")

    notes = result.response.safety_notes
    assert any("shade 10 welding helmet" in n for n in notes)   # Claude's
    assert len(notes) >= 2                                        # + overlay


def test_overlay_dedupes_against_claude_notes(scripted_client, monkeypatch):
    """Overlay's candidate note and Claude's note start with the
    same 80-char prefix → the overlay doesn't duplicate it."""
    hits = [
        _hit(3, "Safety", "Warning: always wear PPE before operating the welder."),
    ]
    _mock_pipeline(monkeypatch, hits)
    scripted_client([
        {"intent": "setup"},
        {
            "answer_text": "Setup instructions.",
            "artifact_type": "text",
            "artifact_payload": None,
            "citations": [],
            "confidence_band": "high",
            "safety_notes": [
                "Warning: always wear PPE before operating the welder.  Confirm PPE is rated.",
            ],
        },
    ])
    result = _call("Setup steps?")

    notes = result.response.safety_notes
    # Only one note about PPE (Claude's, kept verbatim).
    ppe = [n for n in notes if "PPE before operating the welder" in n]
    assert len(ppe) == 1


# ── Flag gating ───────────────────────────────────────────────────────────

def test_overlay_off_preserves_preR7_behaviour(
    scripted_client, monkeypatch,
):
    """Flip SAFETY_OVERLAY_ENABLED off → overlay skipped, only
    Claude's own safety_notes survive."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "SAFETY_OVERLAY_ENABLED", False)

    hits = [
        _hit(3, "Safety Warnings", "Warning: wear PPE and ventilate."),
    ]
    _mock_pipeline(monkeypatch, hits)
    scripted_client([
        {"intent": "setup"},
        {
            "answer_text": "Do steps.",
            "artifact_type": "text",
            "artifact_payload": None,
            "citations": [],
            "confidence_band": "high",
            "safety_notes": [],   # Claude empty.
        },
    ])
    result = _call("Setup?")
    # Overlay disabled → no notes leaked in.
    assert result.response.safety_notes == []
