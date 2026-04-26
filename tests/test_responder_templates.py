"""Layer-3 templated fallback (``app.responder_templates``).

Pure functions, deterministic — these tests don't touch the responder
or any Claude calls.  They lock the user-facing copy + shape so a
future refactor doesn't accidentally produce silence.
"""

from __future__ import annotations

from app.responder_templates import build_template
from app.retrieval import RetrievalResult


def _hit(page: int, section: str, text: str) -> RetrievalResult:
    return RetrievalResult(
        chunk_id=f"c{page}", chunk_type="text", page_number=page,
        section_heading=section, text=text,
        rrf_score=0.5, image_path=None,
        semantic_rank=1, lexical_rank=1,
    )


def test_question_intent_template_includes_apology_and_bullets():
    hits = [
        _hit(7, "Specs", "Maximum input voltage 240 VAC at 60 Hz."),
        _hit(18, "Duty Cycle", "60% duty cycle at 140 A on 240V."),
    ]
    out = build_template("question", "What's the duty cycle?", hits)
    assert out["confidence_band"] == "low"
    assert out["artifact_type"] == "text"
    assert out["artifact_payload"] is None
    text = out["answer_text"]
    assert "couldn't fully process" in text
    assert "Page 7" in text
    assert "Specs" in text
    assert "Page 18" in text
    assert "Click Retry" in text or "rephrasing" in text


def test_artifact_intents_get_named_apology():
    """Diagram / flowchart / calculator / configurator each get a
    named template that mentions which artifact failed."""
    for intent, name in (
        ("diagram", "diagram"),
        ("flowchart", "flowchart"),
        ("calculator", "calculator"),
        ("configurator", "settings configurator"),
    ):
        out = build_template(intent, "x", hits=[])
        assert name in out["answer_text"], f"{intent}: {name} not in body"
        # Artifact intents fall back to text — never fabricate the artifact.
        assert out["artifact_type"] == "text"
        assert out["confidence_band"] == "low"


def test_artifact_intent_template_surfaces_retrieval_bullets():
    """When retrieval produced hits, the artifact-unavailable template
    must surface them — the old template discarded the hits list and
    showed a content-free "click retry" message, which rendered as
    useless to the user."""
    hits = [
        _hit(18, "Basic Wire Welding", "Set voltage per page 18 diagram."),
        _hit(28, "Basic TIG / Stick Welding", "DCEN for steel; DCEP for aluminum."),
    ]
    out = build_template("configurator", "settings for 5mm carbon steel", hits)

    text = out["answer_text"]
    # Headline explains why the artifact wasn't built.
    assert "couldn't build" in text.lower() or "manual doesn't" in text.lower()
    # Top-2 bullets surface by page + section.
    assert "Page 18" in text
    assert "Basic Wire Welding" in text
    assert "Page 28" in text
    assert "Basic TIG / Stick Welding" in text
    # Citations come through for the page-viewer click path.
    assert len(out["citations"]) == 2
    assert out["citations"][0]["page"] == 18
    assert out["citations"][1]["page"] == 28
    # Artifact shape stays text — never fabricate a configurator.
    assert out["artifact_type"] == "text"
    assert out["artifact_payload"] is None
    assert out["confidence_band"] == "low"


def test_safety_intent_has_extra_caution():
    """Safety-domain template adds a 'consult the manual directly'
    nudge that the generic template doesn't."""
    out = build_template("safety", "x", hits=[])
    body = out["answer_text"].lower()
    assert "safety" in body
    assert "consult the manual" in body
    assert "1-800-444-3353" in out["answer_text"]


def test_no_hits_still_produces_a_response():
    """When retrieval returned nothing, the template still renders
    (no bullets, but the apology + retry copy are there)."""
    out = build_template("question", "x", hits=[])
    assert out["answer_text"]
    assert out["citations"] == []
    assert "couldn't fully process" in out["answer_text"]


def test_citations_built_from_top_two_hits():
    """The citations list is derived from the first two retrieval hits
    so the frontend's chip + Sources footer have something to render."""
    hits = [_hit(i, f"Section {i}", f"text {i}") for i in range(5)]
    out = build_template("question", "x", hits)
    assert len(out["citations"]) == 2
    assert out["citations"][0]["page"] == 0
    assert out["citations"][1]["page"] == 1
