"""Phase W-13 — downgrade ladder (rung 4: text fallback).

When the verifier exhausts ``VERIFIER_MAX_REDOS`` on a diagram-quality
failure, the orchestrator falls back to ``OutputType.TEXT`` and
re-runs the responder so the user receives a bulleted explanation
instead of a low-confidence broken diagram.

Pins:
  * ``_is_diagram_quality_reason`` recognises every W-11 / W-12 /
    shape-check failure prefix.
  * On a diagram-subtype turn that exhausts redos with a structural
    failure, the orchestrator emits ``EventType.DOWNGRADE`` and sets
    ``plan.effective_artifact_type = OutputType.TEXT``.
  * ``TurnResult.downgrade_ladder`` records the rung.
  * Non-diagram accept-after-max-redos (e.g. ungrounded numerics on
    a calculator turn) does NOT trigger downgrade — only
    diagram-quality failures do.
"""

from __future__ import annotations

import pytest

from app.agents import orchestrator as orch
from app.agents import _cache, _circuit_breaker
from app.schemas.agent import EventType, OutputType


@pytest.fixture(autouse=True)
def enable_verifier(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "VERIFIER_ENABLED", True)
    monkeypatch.setattr(cfg, "VERIFIER_MAX_REDOS", 1)
    monkeypatch.setattr(cfg, "AGENT_CACHE_ENABLED", False)
    yield


@pytest.fixture(autouse=True)
def fresh_caches():
    _cache.set_client_for_tests(None)
    _cache.clear_all_for_tests()
    _circuit_breaker.set_breaker_for_tests(None)
    yield
    _cache.set_client_for_tests(None)
    _circuit_breaker.set_breaker_for_tests(None)


@pytest.fixture
def fat_retrieve(monkeypatch):
    from app.services.retrieval.types import RetrievalResult
    import app.services.retrieval.hybrid as hybrid

    pack = [
        RetrievalResult(
            chunk_id=f"c{i}", chunk_type="text", page_number=7 + i,
            section_heading="Setup",
            text=f"chunk {i} describing the welder layout.",
            image_path=None, rrf_score=0.18, semantic_rank=i + 1,
            lexical_rank=None,
        )
        for i in range(4)
    ]
    monkeypatch.setattr(hybrid, "retrieve", lambda **kw: list(pack))
    return pack


# ── Unit: _is_diagram_quality_reason ───────────────────────────────────────

@pytest.mark.parametrize("reason", [
    "flowchart_too_sparse:3",
    "structural_orphan_node:ORPHAN",
    "spatial_unbounded_viewbox",
    "component_not_grounded:Unobtainium",
    "geometric_value_not_grounded:99°",
    "structural_edge_unlabeled:A->B",
])
def test_is_diagram_quality_reason_recognises_failure_codes(reason: str):
    assert orch._is_diagram_quality_reason(reason) is True


@pytest.mark.parametrize("reason", [
    "ungrounded_numeric_spans",
    "tool_not_invoked:run_calculator",
    "safety_callout_missing_or_paraphrased",
    "grounded_and_safety_ok",
    # Shape misses are intentionally NOT treated as diagram-quality —
    # the right fix is retry-with-hint, not fallback to text.
    "artifact_shape_mismatch:flowchart",
    "artifact_missing:diagram_structural",
    "",
    None,
])
def test_is_diagram_quality_reason_ignores_non_quality_codes(reason):
    assert orch._is_diagram_quality_reason(reason) is False


# ── Integration: orchestrator falls back to text on structural failure ────

def _sparse_flowchart_response():
    """A flowchart Response that fails the W-12 quality floor
    (too few nodes).  Bypasses the responder's tool-use parser by
    injecting a Response directly so the artifact_payload is a bare
    string (canonical post-normalisation shape the verifier expects
    for string-variant subtypes)."""
    from app.schemas.agent import Citation, Response as Resp
    return Resp(
        answer_text="Here is a sketch.",
        citations=[Citation(page=7, section="Setup", chunk_id="c0")],
        artifact_payload="flowchart TD; A[Start]-->B[End]",  # 2 nodes → sparse
        safety_notes=[], confidence_band="high", unresolved=[],
        skill_used="troubleshooting.md",
    )


def _grounded_text_fallback_response():
    """Text Response the downgrade path produces after rung 4."""
    from app.schemas.agent import Citation, Response as Resp
    return Resp(
        answer_text=(
            "I couldn't render this as a diagram, so here's a "
            "step-by-step explanation.\n\n"
            "- Step 1: connect the ground clamp.\n"
            "- Step 2: set the gas flow.\n"
            "- Step 3: strike the arc."
        ),
        citations=[Citation(page=7, section="Setup", chunk_id="c0")],
        artifact_payload=None,
        safety_notes=[], confidence_band="medium", unresolved=[],
        skill_used="general.md",
    )


def _good_flowchart_response():
    """Flowchart Response that passes W-12 quality floor — 6 nodes,
    every non-terminal has an outgoing edge, no orphans."""
    from app.schemas.agent import Citation, Response as Resp
    return Resp(
        answer_text="Troubleshooting flow.",
        citations=[Citation(page=7, section="Setup", chunk_id="c0")],
        artifact_payload=(
            "flowchart TD; "
            "A[Check power]-->B[Check wire feeder]-->C[Check gas]"
            "-->D[Inspect tip]-->E[Test arc]-->F[Resume welding]"
        ),
        safety_notes=[], confidence_band="high", unresolved=[],
        skill_used="troubleshooting.md",
    )


def test_downgrade_to_text_fires_when_flowchart_fails_quality_floor(
    fat_retrieve, fake_llm, monkeypatch,
):
    """End-to-end: a ``troubleshooting`` plan emits FLOWCHART; a
    too-sparse flowchart fails W-12 on every retry; after
    max_redos the orchestrator runs the text-fallback responder
    call and emits ``EventType.DOWNGRADE``.

    ``_responder.respond`` is monkeypatched directly so we control
    the Response shape without going through the tool-use parser's
    dict-enforcement layer — verifier shape-check expects bare-string
    artifact_payload for string-variant subtypes."""
    from app.agents import responder as _responder
    call_count = {"n": 0, "downgrade_call_saw_output_type": None}

    def _respond(plan, evidence, *, hint=None):
        call_count["n"] += 1
        if hint and "DOWNGRADE:" in hint:
            call_count["downgrade_call_saw_output_type"] = plan.output_type.value
            return _grounded_text_fallback_response()
        return _sparse_flowchart_response()

    monkeypatch.setattr(_responder, "respond", _respond)

    # Reasoning stage still uses the LLM fake.
    fake_llm({"summary": "troubleshoot the symptom", "key_points": []})

    result = orch.run_turn(
        "My wire is not feeding.",
        document_id="d", session_id="s-downgrade-1",
    )

    types_ = [e.type for e in result.events]
    assert EventType.DOWNGRADE in types_

    dg_events = [e for e in result.events if e.type == EventType.DOWNGRADE]
    assert len(dg_events) == 1
    payload = dg_events[0].payload
    assert payload["rung"] == 4
    assert payload["from"] == "flowchart"
    assert payload["to"] == "text"
    assert "flowchart_too_sparse" in payload["reason"] or "after_max_redos" in payload["reason"]

    # Plan records the effective type.
    assert result.plan.effective_artifact_type == OutputType.TEXT
    # Ladder records the rung.
    assert len(result.downgrade_ladder) == 1
    assert result.downgrade_ladder[0]["rung"] == 4
    # Response was replaced with the text fallback.
    assert result.response is not None
    assert "couldn't render" in result.response.answer_text.lower()


def test_non_diagram_accept_after_max_redos_does_not_trigger_downgrade(
    fat_retrieve, fake_llm,
):
    """A calculator turn that exhausts max redos on *ungrounded
    numerics* (not a diagram-quality failure) must not downgrade —
    the user gets the low-confidence calculator response."""
    # Duty-cycle query → CALCULATOR output.  Return an answer whose
    # numbers aren't grounded in evidence so the verifier would REDO
    # for grounding.  After max redos, ACCEPT-low; no downgrade.
    ungrounded_calc_response = {
        "answer_text": "At 500 A, duty cycle is 99%.",  # neither in evidence
        "citations": [{"page": 7, "section": "Specs"}],
        "artifact_payload": {"current_amps": 500, "duty_cycle_percent": 99},
        "safety_notes": [],
        "confidence_band": "high",
        "unresolved": [],
    }
    fake_llm(ungrounded_calc_response)
    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-downgrade-2",
    )
    types_ = [e.type for e in result.events]
    # No DOWNGRADE event; calculator path stays as-is.
    assert EventType.DOWNGRADE not in types_
    assert result.plan.effective_artifact_type == OutputType.CALCULATOR
    assert result.downgrade_ladder == []


def test_happy_path_diagram_does_not_trigger_downgrade(
    fat_retrieve, fake_llm, monkeypatch,
):
    """A grounded flowchart that passes W-12 / W-11 on first try
    must not touch the downgrade ladder.  The tool-invocation check
    is bypassed here by returning a Response that carries the
    needed tool data_hit — we're isolating the downgrade path.
    """
    from app.agents import responder as _responder
    from app.schemas.agent import EvidenceDataHit
    from app.agents import retrieval_agent as ra

    # Feed a lookup_troubleshooting data_hit so the tool check passes.
    original_gather = ra.gather_evidence

    def _gather(plan, **kw):
        ev = original_gather(plan, **kw)
        ev.data_hits = [EvidenceDataHit(
            tool="lookup_troubleshooting",
            payload={"symptom": "wire not feeding"},
            source_pages=[7], source_sections=["Setup"],
        )]
        return ev

    monkeypatch.setattr(ra, "gather_evidence", _gather)
    monkeypatch.setattr(_responder, "respond",
                        lambda plan, ev, *, hint=None: _good_flowchart_response())
    fake_llm({"summary": "x", "key_points": []})

    result = orch.run_turn(
        "My wire is not feeding.",
        document_id="d", session_id="s-downgrade-3",
    )
    assert EventType.DOWNGRADE not in [e.type for e in result.events]
    assert result.downgrade_ladder == []
    assert result.plan.effective_artifact_type == OutputType.FLOWCHART


def test_text_fallback_response_confidence_is_low(
    fat_retrieve, fake_llm, monkeypatch,
):
    """Per the plan: confidence band drops one step per downgrade
    rung.  Rung 4 always lands at low (the VERIFIER_UNAVAILABLE
    confidence)."""
    from app.agents import responder as _responder

    def _respond(plan, evidence, *, hint=None):
        if hint and "DOWNGRADE:" in hint:
            return _grounded_text_fallback_response()
        return _sparse_flowchart_response()

    monkeypatch.setattr(_responder, "respond", _respond)
    fake_llm({"summary": "x", "key_points": []})
    result = orch.run_turn(
        "My wire is not feeding.",
        document_id="d", session_id="s-downgrade-4",
    )
    assert result.response is not None
    # Confidence dropped to the floor (low by default).
    assert result.response.confidence_band == "low"


def test_downgrade_event_carries_note_for_frontend_copy(
    fat_retrieve, fake_llm, monkeypatch,
):
    """Frontend AnswerBlock reads the DOWNGRADE event's ``note``
    field to render the 'showing X instead of Y' chip."""
    from app.agents import responder as _responder

    def _respond(plan, evidence, *, hint=None):
        if hint and "DOWNGRADE:" in hint:
            return _grounded_text_fallback_response()
        return _sparse_flowchart_response()

    monkeypatch.setattr(_responder, "respond", _respond)
    fake_llm({"summary": "x", "key_points": []})
    result = orch.run_turn(
        "My wire is not feeding.",
        document_id="d", session_id="s-downgrade-5",
    )
    dg = next(e for e in result.events if e.type == EventType.DOWNGRADE)
    assert "note" in dg.payload
    assert "couldn't render" in dg.payload["note"].lower()
