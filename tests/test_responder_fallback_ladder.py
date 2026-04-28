"""Layer 1 → Layer 2 → Layer 3 fallback ladder integration tests.

Proves the W-21 guarantee: **every query produces a response**.  No
scripted failure path produces an empty result.
"""

from __future__ import annotations

from typing import Any

import pytest

from app import claude as claude_mod, config as _cfg


class _LadderClient:
    """Test fake that lets us script (a) the with-memory path's tuple
    response, and (b) the without-memory path's single response.
    Distinguishes the two so we can verify the ladder fires the right
    fallback."""

    def __init__(
        self,
        *,
        intent_response: dict | None = None,
        with_memory_response: tuple[dict | None, str] | None = None,
        without_memory_response: dict | None = None,
        suggest_response: dict | None = None,
    ) -> None:
        self.intent_response = intent_response
        self.with_memory_response = with_memory_response
        self.without_memory_response = without_memory_response
        self.suggest_response = suggest_response or {"suggestions": ["a", "b"]}
        self.with_memory_calls: int = 0
        self.without_memory_calls: int = 0
        self.intent_calls: int = 0
        self.suggest_calls: int = 0

    def tool_call(self, system, user, tool, **kw):
        # Dispatch by tool name — every Claude path in the responder
        # uses one of three tool names.
        name = tool.get("name", "")
        if name == "classify_intent":
            self.intent_calls += 1
            return self.intent_response
        if name == "suggest_next_steps":
            self.suggest_calls += 1
            return self.suggest_response
        # Anything else (submit_response / submit_diagram) is a Layer-2
        # without-memory call.
        self.without_memory_calls += 1
        return self.without_memory_response

    def tool_call_with_memory(self, system, user, tool, memory_tool, **kw):
        self.with_memory_calls += 1
        return self.with_memory_response or (None, "no_progress")


@pytest.fixture
def install_client():
    installed: list[_LadderClient] = []

    def _install(**kw) -> _LadderClient:
        c = _LadderClient(**kw)
        claude_mod.set_client(c)
        installed.append(c)
        return c

    yield _install
    claude_mod.set_client(None)


@pytest.fixture
def memory_on(monkeypatch, tmp_path):
    """Enable the memory tool flag for the test suite + scope to tmp."""
    monkeypatch.setattr(_cfg, "MEMORY_TOOL_ENABLED", True)
    monkeypatch.setattr(_cfg, "SESSION_MEMORY_READ_ENABLED", True)
    monkeypatch.setattr(_cfg, "SESSION_MEMORY_WRITE_ENABLED", True)
    monkeypatch.setattr(_cfg, "MEMORIES_DIR", tmp_path)


def _mock_pipeline(monkeypatch):
    from app import retrieval as _r
    import app.responder as _resp
    from app.retrieval import RetrievalResult

    hits = [
        RetrievalResult(
            chunk_id="c1", chunk_type="text", page_number=7,
            section_heading="Specs",
            text="Rated output current at 60% duty cycle is 140 A.",
            rrf_score=0.9, image_path=None,
            semantic_rank=1, lexical_rank=1,
        ),
        RetrievalResult(
            chunk_id="c2", chunk_type="text", page_number=18,
            section_heading="Duty Cycle",
            text="240V model duty cycle at 200 A is 25%.",
            rrf_score=0.8, image_path=None,
            semantic_rank=2, lexical_rank=2,
        ),
    ]
    monkeypatch.setattr(_r, "retrieve", lambda *a, **kw: list(hits))
    monkeypatch.setattr(_resp, "retrieve", lambda *a, **kw: list(hits))
    monkeypatch.setattr(_resp, "load_history", lambda _sid: [])
    monkeypatch.setattr(_resp, "_document_is_ready", lambda _doc_id: True)


def _good_intent(intent: str = "question") -> dict:
    return {
        "intents": [{"label": intent, "confidence": 0.95}],
        "primary_reason": "ok",
        "intent": intent,
    }


def _good_response() -> dict:
    return {
        "answer_text":   "The duty cycle is 60% at 140 A on 240V.",
        "artifact_type": "text",
        "artifact_payload": None,
        "citations":     [{"page": 7, "section": "Specs"}],
        "confidence_band": "high",
        "safety_notes":   [],
    }


def _call(question: str = "What's the duty cycle?"):
    from app.responder import answer_turn
    return answer_turn(
        question=question, session_id="s-ladder",
        document_id="d1", history=[],
    )


def test_layer1_success_does_not_fall_back(install_client, memory_on, monkeypatch):
    _mock_pipeline(monkeypatch)
    client = install_client(
        intent_response=_good_intent(),
        with_memory_response=(_good_response(), "ok"),
    )
    result = _call()
    assert result.response is not None
    assert result.response.confidence_band == "high"
    assert result.layer_used == "primary"
    # Layer 2 + Layer 3 did NOT fire.
    assert client.with_memory_calls >= 1
    assert client.without_memory_calls == 0  # no Layer-2 call


def test_layer1_fail_layer2_succeeds(install_client, memory_on, monkeypatch):
    """W-21: when memory loop exhausts (None + reason), Layer 2 fires
    a no-memory call.  User gets an answer; templated Layer 3 doesn't fire."""
    _mock_pipeline(monkeypatch)
    client = install_client(
        intent_response=_good_intent(),
        with_memory_response=(None, "max_iters"),     # memory loop exhausted
        without_memory_response=_good_response(),     # no-memory call works
    )
    result = _call()
    assert result.response is not None
    # Layer 2 marker.
    assert result.layer_used == "no_memory"
    assert client.without_memory_calls >= 1


def test_layer1_and_layer2_fail_layer3_template_fires(
    install_client, memory_on, monkeypatch,
):
    """The headline guarantee: when both Claude paths fail, the user
    still sees a response — synthesised from retrieval evidence."""
    _mock_pipeline(monkeypatch)
    install_client(
        intent_response=_good_intent(),
        with_memory_response=(None, "timeout"),
        without_memory_response=None,                 # Layer 2 also fails
    )
    result = _call()
    assert result.response is not None
    assert result.layer_used == "template"
    assert result.response.confidence_band == "low"
    text = result.response.answer_text
    assert "couldn't fully process" in text
    # Retrieval bullets included.
    assert "Page 7" in text
    assert "Page 18" in text
    # No error event — the user got an answer.
    error_events = [e for e in result.events if e.get("type") == "error"]
    assert not error_events


def test_layer3_template_includes_top_two_retrieval_bullets(
    install_client, memory_on, monkeypatch,
):
    """Verify the template formatting carries the retrieval payload."""
    _mock_pipeline(monkeypatch)
    install_client(
        intent_response=_good_intent(),
        with_memory_response=(None, "no_progress"),
        without_memory_response=None,
    )
    result = _call()
    text = result.response.answer_text
    # Both top hits surface; section headings are visible.
    assert "Specs" in text
    assert "Duty Cycle" in text


def test_layer3_for_diagram_intent_degrades_to_text(
    install_client, memory_on, monkeypatch,
):
    """Diagram intent that exhausts both Claude paths gets a text
    apology + retry CTA, not a fabricated SVG."""
    _mock_pipeline(monkeypatch)
    # Phase C evidence-reroute needs a figure chunk to keep the
    # diagram intent intact; otherwise the reroute flips to question
    # and the diagram-specific template never fires.
    from app import retrieval as _r
    import app.responder as _resp
    from app.retrieval import RetrievalResult
    hits_with_figure = [RetrievalResult(
        chunk_id="f1", chunk_type="figure", page_number=7,
        section_heading="Specs",
        text="Figure fig_7_1: diagram placeholder.",
        rrf_score=0.95, image_path=None,
        semantic_rank=1, lexical_rank=1,
    )]
    monkeypatch.setattr(_r, "retrieve", lambda *a, **kw: list(hits_with_figure))
    monkeypatch.setattr(_resp, "retrieve", lambda *a, **kw: list(hits_with_figure))
    install_client(
        intent_response=_good_intent("diagram"),
        with_memory_response=(None, "max_iters"),
        without_memory_response=None,
    )
    result = _call()
    assert result.response is not None
    assert result.layer_used == "template"
    assert result.response.artifact_payload is None
    # Apology text mentions "diagram" + a retry path.
    text = result.response.answer_text
    assert "diagram" in text.lower()
    assert "Retry" in text or "retry" in text.lower()


def test_text_only_final_memory_loop_yields_layer1_answer(
    install_client, memory_on, monkeypatch,
):
    """When the memory loop ends with text blocks instead of a
    submit_response tool_use, the text is wrapped as a synthetic
    Layer-1 answer rather than falling through to Layer 2.  Zero
    extra Claude calls get made."""
    _mock_pipeline(monkeypatch)
    synthetic = {
        "answer_text":      "The manual covers duty cycle on pages 18–19.",
        "artifact_type":    "text",
        "artifact_payload": None,
        "citations":        [],
        "confidence_band":  "low",
        "safety_notes":     [],
    }
    client = install_client(
        intent_response=_good_intent(),
        # Memory-loop returns the synthetic dict with the new reason.
        with_memory_response=(synthetic, "text_only_final"),
        # If Layer 2 fires, the test fails (without_memory_response=None
        # would force a template fallback; we don't want that).
        without_memory_response=None,
    )
    result = _call()

    assert result.response is not None
    assert result.layer_used == "primary"
    assert "duty cycle" in result.response.answer_text.lower()
    # Critical: no Layer-2 call happened.
    assert client.without_memory_calls == 0


def test_no_scripted_failure_produces_silent_result(
    install_client, memory_on, monkeypatch,
):
    """Canary for the W-21 guarantee — even with the most pathological
    setup (every Claude call returns None), a token event fires."""
    _mock_pipeline(monkeypatch)
    install_client(
        intent_response=_good_intent(),
        with_memory_response=(None, "api_error"),
        without_memory_response=None,
    )
    result = _call()
    token_events = [e for e in result.events if e.get("type") == "token"]
    artifact_events = [e for e in result.events if e.get("type") == "artifact"]
    # AT LEAST ONE renderable event landed on the wire.
    assert token_events or artifact_events


from app.responder import _evidence_reroute_intent


def _mk_hit(chunk_type: str) -> "RetrievalResult":
    from app.retrieval import RetrievalResult
    return RetrievalResult(
        chunk_id="c", chunk_type=chunk_type, page_number=1,
        section_heading="X", text="...", rrf_score=0.5,
        image_path=None, semantic_rank=1, lexical_rank=1,
    )


def test_reroute_configurator_without_tables_to_question():
    """Configurator intent + top-10 hits contain no table-type chunks
    → reroute to question."""
    hits = [_mk_hit("text"), _mk_hit("text"), _mk_hit("warning")]
    final, reason = _evidence_reroute_intent("configurator", hits)
    assert final == "question"
    assert reason and "table" in reason


def test_keep_configurator_when_table_present():
    """Configurator stays if any table-type chunk appears in top-10."""
    hits = [_mk_hit("text"), _mk_hit("table_spec")]
    final, reason = _evidence_reroute_intent("configurator", hits)
    assert final == "configurator"
    assert reason is None


def test_reroute_flowchart_without_steps_or_troubleshooting():
    hits = [_mk_hit("text"), _mk_hit("warning")]
    final, reason = _evidence_reroute_intent("flowchart", hits)
    assert final == "question"


def test_keep_flowchart_when_steps_present():
    hits = [_mk_hit("text"), _mk_hit("steps")]
    final, reason = _evidence_reroute_intent("flowchart", hits)
    assert final == "flowchart"


def test_reroute_diagram_without_figure_or_table():
    hits = [_mk_hit("text"), _mk_hit("steps")]
    final, reason = _evidence_reroute_intent("diagram", hits)
    assert final == "question"


def test_keep_diagram_when_figure_present():
    hits = [_mk_hit("figure"), _mk_hit("text")]
    final, reason = _evidence_reroute_intent("diagram", hits)
    assert final == "diagram"


def test_dispatch_map_chunk_types_match_chunker_emissions():
    """Phase F drift guard: every chunk type referenced by the dispatch
    map must actually be emitted by the chunker, otherwise the mapped
    intent silently over-reroutes to ``question`` on every turn."""
    from app.ingestion.chunker import ALL_CHUNK_TYPES
    from app.responder.intent import _ARTIFACT_INTENT_REQUIRED_CHUNK_TYPES

    referenced: set[str] = set().union(*_ARTIFACT_INTENT_REQUIRED_CHUNK_TYPES.values())
    unknown = referenced - ALL_CHUNK_TYPES
    assert not unknown, (
        f"Dispatch map references unknown chunk types {sorted(unknown)!r}; "
        f"chunker emits {sorted(ALL_CHUNK_TYPES)!r}"
    )


def test_keep_calculator_when_table_spec_present():
    """Phase F regression: a table_spec chunk (singular — what the chunker
    actually emits) must satisfy the calculator routing requirement."""
    hits = [_mk_hit("text"), _mk_hit("table_spec")]
    final, reason = _evidence_reroute_intent("calculator", hits)
    assert final == "calculator"
    assert reason is None


def test_text_intents_never_rerouted():
    """question / setup / troubleshooting / safety / clarify are
    exempt — the reroute only applies to artifact intents."""
    hits = [_mk_hit("text")]
    for t in ("question", "setup", "troubleshooting", "safety", "clarify"):
        final, reason = _evidence_reroute_intent(t, hits)
        assert final == t
        assert reason is None
