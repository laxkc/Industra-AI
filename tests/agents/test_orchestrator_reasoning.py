"""Phase V-5 — Orchestrator integration of the reasoning stage.

These tests exercise the wiring rather than the reasoner internals
(those live in ``test_reasoner.py``).  We pin three behaviours:

* When ``plan.requires_reasoning`` is True and the reasoner returns a
  non-empty trace, a ``TOKEN`` event with ``payload.stage="reasoning"``
  is emitted between EVIDENCE and the final TOKEN/ARTIFACT.
* When ``plan.requires_reasoning`` is False, no reasoning TOKEN event
  is emitted — the reasoner is never called.
* The reasoning trace is forwarded to the responder via the ``hint``
  kwarg so the final answer can reflect it.
"""

from __future__ import annotations

import pytest

from app.agents import orchestrator as orch
from app.agents import _cache, _circuit_breaker
from app.schemas.agent import EventType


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
def fake_retrieve(monkeypatch):
    """Local override — comparison turns are retrieval-only and have no
    data_hits, so the shared 2-chunk fixture in conftest tips
    ``Evidence.is_thin()`` and short-circuits to clarify before the
    reasoning stage runs.  This fixture supplies ≥ 3 strong chunks."""
    from app.services.retrieval.types import RetrievalResult
    import app.services.retrieval.hybrid as hybrid

    pack = [
        RetrievalResult(
            chunk_id=f"c{i}", chunk_type="text", page_number=7 + i,
            section_heading="Specifications",
            text=f"chunk {i} body — duty cycle and amperage data.",
            image_path=None, rrf_score=0.18, semantic_rank=i + 1,
            lexical_rank=None,
        )
        for i in range(4)
    ]

    def _call(*, query=None, document_id=None, top_k=10, **kw):
        return list(pack)

    monkeypatch.setattr(hybrid, "retrieve", _call)
    return pack


def _comparison_response():
    return {
        "answer_text": "MIG runs higher amperage than TIG for thick steel.",
        "citations": [{"page": 7, "section": "Specs", "chunk_id": "c1"}],
        "artifact_payload": {
            "title": "MIG vs TIG",
            "columns": ["Process", "Amps"],
            "rows": [["MIG", "200"], ["TIG", "150"]],
        },
        "safety_notes": [],
        "confidence_band": "high",
        "unresolved": [],
    }


def _duty_cycle_response():
    return {
        "answer_text": "At 200 A on 240 VAC, the MIG duty cycle is 25%.",
        "citations": [{"page": 7, "section": "Specs", "chunk_id": "c1"}],
        "artifact_payload": {"duty_cycle_percent": 25},
        "safety_notes": [],
        "confidence_band": "high",
        "unresolved": [],
    }


def _routing_client(*, reasoning, responder):
    """Build a FakeClient response callable that hands back distinct
    payloads depending on which tool the orchestrator is invoking."""
    captured: dict = {"hints": [], "tools": []}

    def _fn(system, user, tool, **kw):
        captured["tools"].append(tool["name"])
        if tool["name"] == "submit_reasoning":
            return reasoning
        # Track the responder's user prompt so we can assert the hint
        # was forwarded.
        captured["hints"].append(user)
        return responder

    return _fn, captured


# ── 1. requires_reasoning=True → reasoning TOKEN event emitted ─────────────

def test_reasoning_token_event_emitted_for_comparison_turn(fake_retrieve, fake_llm):
    fn, captured = _routing_client(
        reasoning={"summary": "Compare amperage and voltage.",
                   "key_points": ["amperage range", "input voltage"]},
        responder=_comparison_response(),
    )
    fake_llm(fn)

    result = orch.run_turn(
        "Compare MIG, TIG, and Stick welding specifications.",
        document_id="d", session_id="s-reason-1",
    )

    # The reasoning trace surfaces on the TurnResult ...
    assert result.reasoning is not None
    assert result.reasoning.summary == "Compare amperage and voltage."
    assert result.reasoning.source == "llm"

    # ... and as a TOKEN event tagged with ``stage="reasoning"``.
    reasoning_tokens = [
        e for e in result.events
        if e.type == EventType.TOKEN and e.payload.get("stage") == "reasoning"
    ]
    assert len(reasoning_tokens) == 1
    payload = reasoning_tokens[0].payload
    assert payload["summary"] == "Compare amperage and voltage."
    assert payload["key_points"] == ["amperage range", "input voltage"]


def test_reasoning_token_event_lands_after_evidence_and_before_final_artifact(
    fake_retrieve, fake_llm,
):
    fn, _captured = _routing_client(
        reasoning={"summary": "Pick rows by process.", "key_points": []},
        responder=_comparison_response(),
    )
    fake_llm(fn)

    result = orch.run_turn(
        "Compare MIG, TIG, and Stick welding specifications.",
        document_id="d", session_id="s-reason-2",
    )

    types_ = [e.type for e in result.events]
    # EVIDENCE always precedes the reasoning TOKEN; the final TOKEN/ARTIFACT
    # always follows it.
    evidence_idx = types_.index(EventType.EVIDENCE)
    reasoning_idx = next(
        i for i, e in enumerate(result.events)
        if e.type == EventType.TOKEN and e.payload.get("stage") == "reasoning"
    )
    final_idx = next(
        i for i, t in enumerate(types_)
        if i > reasoning_idx and t in (EventType.TOKEN, EventType.ARTIFACT)
    )
    assert evidence_idx < reasoning_idx < final_idx


# ── 2. requires_reasoning=False → reasoner is never invoked ────────────────

def test_no_reasoning_token_for_duty_cycle_turn(fake_retrieve, fake_llm):
    fn, captured = _routing_client(
        reasoning={"summary": "should never run", "key_points": []},
        responder=_duty_cycle_response(),
    )
    fake_llm(fn)

    result = orch.run_turn(
        "What is the MIG duty cycle at 200 A on 240 VAC?",
        document_id="d", session_id="s-reason-3",
    )

    reasoning_tokens = [
        e for e in result.events
        if e.type == EventType.TOKEN and e.payload.get("stage") == "reasoning"
    ]
    assert reasoning_tokens == []
    assert result.reasoning is None
    # And the reasoner's tool was never invoked on the LLM client.
    assert "submit_reasoning" not in captured["tools"]


# ── 3. Trace forwards into the responder's hint ────────────────────────────

def test_reasoning_hint_forwarded_into_responder_user_message(
    fake_retrieve, fake_llm,
):
    fn, captured = _routing_client(
        reasoning={"summary": "Highlight duty-cycle and amperage spread.",
                   "key_points": ["amperage range"]},
        responder=_comparison_response(),
    )
    fake_llm(fn)

    orch.run_turn(
        "Compare MIG, TIG, and Stick welding specifications.",
        document_id="d", session_id="s-reason-4",
    )

    # The first responder invocation must have seen the REASONING block.
    assert captured["hints"], "responder was never invoked"
    first_responder_user = captured["hints"][0]
    assert "REASONING:" in first_responder_user
    assert "duty-cycle and amperage spread" in first_responder_user


# ── 4. Empty trace is *not* emitted as a TOKEN event ───────────────────────

def test_empty_reasoning_trace_still_emits_token_event_with_skipped_reason(
    fake_retrieve, fake_llm,
):
    """Phase W-4 (v2 I-2): when the reasoner returns an empty result,
    the orchestrator still emits the TOKEN event — the presence of the
    event proves the stage ran.  Payload carries ``skipped_reason``
    (or a null summary in the llm_no_tool_use path below) so the
    frontend can decide whether to render the reasoning row or hide
    it.  Pre-W-4 this test asserted the event was suppressed; that
    made empty traces indistinguishable from "stage never ran."""
    fn, _captured = _routing_client(
        reasoning={"summary": "", "key_points": []},  # empty dict from LLM
        responder=_comparison_response(),
    )
    fake_llm(fn)

    result = orch.run_turn(
        "Compare MIG, TIG, and Stick welding specifications.",
        document_id="d", session_id="s-reason-5",
    )

    reasoning_tokens = [
        e for e in result.events
        if e.type == EventType.TOKEN and e.payload.get("stage") == "reasoning"
    ]
    # Exactly one event regardless of content.
    assert len(reasoning_tokens) == 1
    payload = reasoning_tokens[0].payload
    assert payload["summary"] == ""
    assert payload["key_points"] == []
    # Source is "llm" because the LLM *did* respond — it just produced
    # an empty dict.  Distinct from the "llm_no_tool_use" skip.
    assert payload["source"] == "llm"


# ── W-4 (v2 I-2): specific skipped_reason paths ─────────────────────────────

def test_reasoning_token_carries_llm_no_tool_use_reason_when_llm_returns_none(
    fake_retrieve, fake_llm,
):
    """LLM returns None (tool_call_no_tool_use) → trace is empty with
    skipped_reason=llm_no_tool_use; TOKEN still emitted."""
    def _fn(system, user, tool, **kw):
        if tool["name"] == "submit_reasoning":
            return None  # simulates LLM refusing / erroring out
        return _comparison_response()

    fake_llm(_fn)
    result = orch.run_turn(
        "Compare MIG, TIG, and Stick welding specifications.",
        document_id="d", session_id="s-reason-6",
    )
    tokens = [e for e in result.events
              if e.type == EventType.TOKEN and e.payload.get("stage") == "reasoning"]
    assert len(tokens) == 1
    payload = tokens[0].payload
    assert payload["source"] == "rule"
    assert payload["skipped_reason"] == "llm_no_tool_use"


def test_reasoning_token_carries_skill_missing_reason(monkeypatch, fake_retrieve, fake_llm):
    """When reasoning.md isn't loaded, TOKEN still fires with
    skipped_reason=skill_missing."""
    from app.agents import _skills
    monkeypatch.setattr(_skills, "get_skill",
                        lambda name: None if name == "reasoning.md" else _skills.get_skill.__wrapped__(name)  # type: ignore[attr-defined]
                        if hasattr(_skills.get_skill, "__wrapped__") else None)

    # Simplify: monkeypatch only for reasoning.md
    original = _skills.get_skill
    monkeypatch.setattr(_skills, "get_skill",
                        lambda name: None if name == "reasoning.md" else original(name))

    fake_llm(_comparison_response())
    result = orch.run_turn(
        "Compare MIG, TIG, and Stick welding specifications.",
        document_id="d", session_id="s-reason-7",
    )
    tokens = [e for e in result.events
              if e.type == EventType.TOKEN and e.payload.get("stage") == "reasoning"]
    assert len(tokens) == 1
    assert tokens[0].payload["skipped_reason"] == "skill_missing"
