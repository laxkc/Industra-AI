"""R-10 — optional diagram planner.

Flag-gated two-step flow for diagram intent:

  plan_diagram  → {views, components, layout}  (structured)
       ↓
  generate_diagram  → SVG  (consumes evidence + PLAN block)

Off by default — ``DIAGRAM_PLANNER_ENABLED=0`` skips the planner
entirely and diagram turns behave exactly as they did pre-R-10.

Tests cover:
  * ``_plan_diagram`` happy path (structured dict → normalised plan)
  * defensive: malformed plan / wrong types / missing fields →
    None (responder continues without the PLAN block, no error)
  * ``_render_diagram_plan`` format stability
  * integration: flag on → planner call happens + PLAN block lands
    in the generate_diagram prompt; flag off → planner skipped
  * R-9 registry check keeps firing on missing plan_diagram.md
"""

from __future__ import annotations

from typing import Any

import pytest

from app import claude as claude_mod
from app.responder import (
    _plan_diagram,
    _render_diagram_plan,
)


# ── Fake client ────────────────────────────────────────────────────────────

class _CapturingClient:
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


# ── _plan_diagram unit tests ──────────────────────────────────────────────

def test_plan_diagram_happy_path(capturing_client):
    capturing_client([{
        "views":      ["front_panel", "rear_panel"],
        "components": ["LCD Display", "Main Control Knob", "Power Switch"],
        "layout":     "row",
    }])
    plan = _plan_diagram(
        "Show front and rear panel side by side",
        "EVIDENCE BLOCK HERE",
    )
    assert plan is not None
    assert plan["views"] == ["front_panel", "rear_panel"]
    assert plan["components"] == ["LCD Display", "Main Control Knob", "Power Switch"]
    assert plan["layout"] == "row"


def test_plan_diagram_passes_question_and_evidence_to_skill(capturing_client):
    client = capturing_client([{
        "views":      ["wiring"],
        "components": ["Welder", "Torch"],
        "layout":     "single",
    }])
    _plan_diagram("Draw a wiring diagram", "Page 14 polarity setup notes.")
    assert len(client.calls) == 1
    prompt = client.calls[0]["user"]
    assert "QUESTION: Draw a wiring diagram" in prompt
    assert "Page 14 polarity setup notes." in prompt


def test_plan_diagram_returns_none_on_null_response(capturing_client):
    capturing_client([None])
    assert _plan_diagram("x", "y") is None


def test_plan_diagram_rejects_empty_views(capturing_client):
    capturing_client([{
        "views":      [],   # schema requires minItems=1; defensive drop
        "components": ["a", "b"],
        "layout":     "single",
    }])
    assert _plan_diagram("x", "y") is None


def test_plan_diagram_rejects_empty_components(capturing_client):
    capturing_client([{
        "views":      ["front_panel"],
        "components": [],
        "layout":     "single",
    }])
    assert _plan_diagram("x", "y") is None


def test_plan_diagram_rejects_unknown_layout(capturing_client):
    """Schema allows single/row/grid only.  Model sometimes emits
    ``vertical`` or ``stacked``; reject so the renderer gets a
    known string."""
    capturing_client([{
        "views":      ["front_panel"],
        "components": ["a", "b"],
        "layout":     "vertical",
    }])
    assert _plan_diagram("x", "y") is None


def test_plan_diagram_filters_empty_items(capturing_client):
    """Empty-string items in lists are dropped during coercion."""
    capturing_client([{
        "views":      ["front_panel", "", None],
        "components": ["Welder", "", "Torch"],
        "layout":     "single",
    }])
    plan = _plan_diagram("x", "y")
    assert plan is not None
    assert plan["views"] == ["front_panel"]
    assert plan["components"] == ["Welder", "Torch"]


def test_plan_diagram_coerces_non_string_items(capturing_client):
    """Model occasionally emits a numeric view name.  Coerce to
    string rather than drop — the renderer handles the rest."""
    capturing_client([{
        "views":      ["front_panel"],
        "components": ["Welder", 42, "Torch"],
        "layout":     "single",
    }])
    plan = _plan_diagram("x", "y")
    assert plan is not None
    assert plan["components"] == ["Welder", "42", "Torch"]


# ── _render_diagram_plan ──────────────────────────────────────────────────

def test_render_plan_contains_every_field():
    plan = {
        "views":      ["front_panel", "rear_panel"],
        "components": ["LCD Display", "Power Switch"],
        "layout":     "row",
    }
    out = _render_diagram_plan(plan)
    assert "views: front_panel, rear_panel" in out
    assert "layout: row" in out
    assert "components (2):" in out
    assert "- LCD Display" in out
    assert "- Power Switch" in out


def test_render_plan_handles_missing_keys_defensively():
    """A minimal dict still renders without crashing."""
    out = _render_diagram_plan({})
    assert "views:" in out
    assert "layout: single" in out
    assert "components (0):" in out


def test_render_plan_is_deterministic():
    plan = {
        "views": ["a", "b"],
        "components": ["x", "y", "z"],
        "layout": "grid",
    }
    assert _render_diagram_plan(plan) == _render_diagram_plan(plan)


# ── Responder integration ─────────────────────────────────────────────────

def _mock_pipeline(monkeypatch):
    from app import retrieval as _r
    import app.responder as _resp
    from app.retrieval import RetrievalResult

    hits = [
        # Phase C requires diagram intent to have a figure chunk in
        # retrieval; otherwise the evidence-reroute kicks in and the
        # diagram skill (including the planner) is bypassed.
        RetrievalResult(
            chunk_id="c0", chunk_type="figure", page_number=7,
            section_heading="Controls",
            text="Figure fig_7_1: Front panel diagram with LCD, knob, switch.",
            rrf_score=0.95, image_path=None,
            semantic_rank=1, lexical_rank=1,
        ),
        RetrievalResult(
            chunk_id="c1", chunk_type="text", page_number=7,
            section_heading="Controls", text="LCD display, main control knob, power switch.",
            rrf_score=0.9, image_path=None,
            semantic_rank=2, lexical_rank=2,
        ),
    ]
    fake = lambda *a, **kw: list(hits)
    monkeypatch.setattr(_r, "retrieve", fake)
    monkeypatch.setattr(_resp, "retrieve", fake)
    monkeypatch.setattr(_resp, "load_history", lambda _sid: [])
    monkeypatch.setattr(_resp, "_document_is_ready", lambda _doc_id: True)


def _call(question: str = "Show the front panel"):
    from app.responder import answer_turn
    return answer_turn(
        question=question, session_id="s1", document_id="d1", history=[],
    )


def _valid_diagram_response() -> dict:
    return {
        "answer_text":   "Front panel diagram.",
        "artifact_type": "diagram_spatial",
        "artifact_payload": {"content": "<svg viewBox='0 0 10 10'/>"},
        "citations":     [{"page": 7, "section": "Controls"}],
        "confidence_band": "high",
    }


def test_flag_on_injects_plan_into_generate_diagram_prompt(
    capturing_client, monkeypatch,
):
    """End-to-end: with the planner flag on, the generate_diagram
    call receives a ``PLAN:`` block in its user message."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_PLANNER_ENABLED", True)
    _mock_pipeline(monkeypatch)

    client = capturing_client([
        # intent
        {"intent": "diagram"},
        # planner
        {
            "views":      ["front_panel"],
            "components": ["LCD Display", "Main Control Knob", "Power Switch"],
            "layout":     "single",
        },
        # generate_diagram
        _valid_diagram_response(),
        # suggest_next
        {"suggestions": ["Draw the rear panel", "Label each socket"]},
    ])
    result = _call()
    assert result.response is not None

    # Planner call happened.
    plan_calls = [c for c in client.calls if c["tool"] == "submit_plan"]
    assert len(plan_calls) == 1

    # generate_diagram prompt carries the PLAN block.
    render_calls = [c for c in client.calls if c["tool"] == "submit_response"]
    assert len(render_calls) == 1
    render_prompt = render_calls[0]["user"]
    assert "PLAN:" in render_prompt
    assert "views: front_panel" in render_prompt
    assert "- LCD Display" in render_prompt


def test_flag_off_skips_planner(capturing_client, monkeypatch):
    """Default path: planner flag off → no submit_plan call, no
    PLAN block in the render prompt.  Pre-R-10 bit-identical."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_PLANNER_ENABLED", False)
    _mock_pipeline(monkeypatch)

    client = capturing_client([
        {"intent": "diagram"},
        _valid_diagram_response(),
        {"suggestions": ["Another", "Thing"]},
    ])
    _call()

    plan_calls = [c for c in client.calls if c["tool"] == "submit_plan"]
    assert plan_calls == []

    render_calls = [c for c in client.calls if c["tool"] == "submit_response"]
    assert len(render_calls) == 1
    assert "PLAN:" not in render_calls[0]["user"]


def test_flag_on_non_diagram_intent_does_not_plan(
    capturing_client, monkeypatch,
):
    """Planner flag is on but the intent isn't diagram → planner
    is NOT called.  Keeps the extra Claude cost scoped."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_PLANNER_ENABLED", True)
    _mock_pipeline(monkeypatch)

    capturing_client([
        {"intent": "question"},
        {
            "answer_text":    "Duty cycle is 25%.",
            "artifact_type":  "text",
            "artifact_payload": None,
            "citations":      [{"page": 7, "section": "Controls"}],
            "confidence_band": "high",
            "safety_notes":   [],
        },
        {"suggestions": ["a", "b"]},
    ])
    result = _call("What's the duty cycle?")
    assert result.response is not None

    client = claude_mod._get_client()
    plan_calls = [c for c in client.calls if c["tool"] == "submit_plan"]
    assert plan_calls == []


def test_flag_on_planner_fails_gracefully(capturing_client, monkeypatch):
    """Planner returns malformed output → skip the PLAN block and
    let generate_diagram run with just evidence.  NO error event —
    the planner is advisory."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_PLANNER_ENABLED", True)
    _mock_pipeline(monkeypatch)

    client = capturing_client([
        {"intent": "diagram"},
        {"views": [], "components": [], "layout": "single"},   # malformed
        _valid_diagram_response(),
        {"suggestions": ["a", "b"]},
    ])
    result = _call()
    # No error event — degradation is silent + graceful.
    assert [e for e in result.events if e["type"] == "error"] == []
    # Render prompt has no PLAN block.
    render_calls = [c for c in client.calls if c["tool"] == "submit_response"]
    assert "PLAN:" not in render_calls[0]["user"]


# ── R-9 interaction ──────────────────────────────────────────────────────

def test_plan_diagram_md_is_in_required_meta_skills():
    """R-10 adds the file to the R-9 meta roster so a missing
    ``plan_diagram.md`` aborts startup even though it's flag-gated."""
    from app.skills import REQUIRED_META_SKILLS
    assert "plan_diagram.md" in REQUIRED_META_SKILLS
