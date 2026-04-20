"""Phase W-10 — per-subtype reasoning scaffolds.

Covers:
  * ``_scaffold_schema_for(plan)`` selects the right variant based on
    ``expected_artifact_type``.
  * ``reason()`` dispatches to the correct tool schema and populates
    ``scaffold`` + ``scaffold_schema`` on the trace.
  * Defensive parses drop malformed components / entities so a
    half-broken LLM response still yields a usable scaffold.
  * ``to_hint()`` renders a ``REASONING_SCAFFOLD:`` block (not the
    legacy ``REASONING:``) when a subtype scaffold is present.
  * The orchestrator forwards ``scaffold`` + ``scaffold_schema`` into
    the reasoning TOKEN event.
"""

from __future__ import annotations

import pytest

from app.agents import orchestrator as orch
from app.agents import reasoner as rz
from app.agents import _cache, _circuit_breaker
from app.schemas.agent import (
    Evidence,
    EvidenceChunk,
    EventType,
    Intent,
    OutputType,
    Plan,
)


# ── Helpers ─────────────────────────────────────────────────────────────────

def _chunks(n: int = 3) -> list[EvidenceChunk]:
    return [
        EvidenceChunk(
            chunk_id=f"c{i}", chunk_type="text", page_number=10 + i,
            section_heading="Specs", text=f"chunk {i}", rrf_score=0.2,
        )
        for i in range(n)
    ]


def _plan(expected: OutputType | None) -> Plan:
    return Plan(
        intent=Intent.SETUP,
        output_type=expected or OutputType.TEXT,
        skill="setup.md",
        confidence=0.85,
        requires_reasoning=True,
        expected_artifact_type=expected,
        raw_question="How is the wire feeder connected?",
    )


# ── _scaffold_schema_for ────────────────────────────────────────────────────

def test_scaffold_schema_for_structural():
    assert rz._scaffold_schema_for(_plan(OutputType.DIAGRAM_STRUCTURAL)) == "structural"


def test_scaffold_schema_for_spatial():
    assert rz._scaffold_schema_for(_plan(OutputType.DIAGRAM_SPATIAL)) == "spatial"


def test_scaffold_schema_for_other_types_is_default():
    for ot in (
        OutputType.FLOWCHART, OutputType.TABLE, OutputType.CARD,
        OutputType.CALCULATOR, OutputType.DIAGRAM, None,
    ):
        assert rz._scaffold_schema_for(_plan(ot)) == "default", f"ot={ot}"


# ── reason() happy paths, per subtype ──────────────────────────────────────

def test_reason_structural_dispatches_to_structural_tool_and_parses(fake_llm):
    captured = {}

    def _fn(system, user, tool, **kw):
        captured["tool_name"] = tool["name"]
        return {
            "summary": "Show feeder → gun wiring path.",
            "components": [
                {"id": "PS", "name": "Power Source", "role": "DC supply"},
                {"id": "WF", "name": "Wire Feeder"},
                {"id": "GN", "name": "Gun",          "role": "output"},
            ],
            "relationships": [
                {"from": "PS", "to": "WF", "verb": "feeds"},
                {"from": "WF", "to": "GN", "verb": "feeds"},
            ],
            "ordering_rationale": "Power flows PS → WF → GN.",
        }

    fake_llm(_fn)
    plan = _plan(OutputType.DIAGRAM_STRUCTURAL)
    trace = rz.reason(plan, Evidence(chunks=_chunks(), data_hits=[]))

    assert captured["tool_name"] == "submit_reasoning_structural"
    assert trace.source == "llm"
    assert trace.scaffold_schema == "structural"
    assert trace.scaffold is not None
    assert len(trace.scaffold["components"]) == 3
    assert trace.scaffold["components"][0]["id"] == "PS"
    assert len(trace.scaffold["relationships"]) == 2
    assert trace.scaffold["ordering_rationale"].startswith("Power flows")
    assert trace.is_empty is False


def test_reason_spatial_dispatches_to_spatial_tool_and_parses(fake_llm):
    captured = {}

    def _fn(system, user, tool, **kw):
        captured["tool_name"] = tool["name"]
        return {
            "summary": "Gun held at 15° push angle.",
            "frame": "workpiece at origin on +X axis, +Y up",
            "entities": [
                {"id": "WP", "name": "Workpiece",
                 "position_described": "horizontal at y=250",
                 "geometric_role": "anchor plane"},
                {"id": "GN", "name": "Gun",
                 "position_described": "15° from vertical, 1/2 in stickout",
                 "geometric_role": "electrode holder"},
            ],
            "constraints": ["15° push angle", "1/2 in stickout"],
        }

    fake_llm(_fn)
    plan = _plan(OutputType.DIAGRAM_SPATIAL)
    trace = rz.reason(plan, Evidence(chunks=_chunks(), data_hits=[]))

    assert captured["tool_name"] == "submit_reasoning_spatial"
    assert trace.source == "llm"
    assert trace.scaffold_schema == "spatial"
    assert trace.scaffold is not None
    assert trace.scaffold["frame"].startswith("workpiece at origin")
    assert len(trace.scaffold["entities"]) == 2
    assert "15° push angle" in trace.scaffold["constraints"]


def test_reason_default_path_still_uses_legacy_tool(fake_llm):
    """A non-diagram plan (e.g. comparison table) still hits the legacy
    ``submit_reasoning`` tool with the ``{summary, key_points}`` shape."""
    captured = {}

    def _fn(system, user, tool, **kw):
        captured["tool_name"] = tool["name"]
        return {"summary": "pick amps and voltage", "key_points": ["amps", "volts"]}

    fake_llm(_fn)
    plan = _plan(OutputType.TABLE)  # triggers default scaffold
    trace = rz.reason(plan, Evidence(chunks=_chunks(), data_hits=[]))

    assert captured["tool_name"] == "submit_reasoning"
    assert trace.scaffold_schema == "default"
    assert trace.scaffold is None
    assert trace.key_points == ["amps", "volts"]


# ── Defensive parsing ──────────────────────────────────────────────────────

def test_structural_parse_drops_components_missing_required_fields(fake_llm):
    fake_llm({
        "summary": "x",
        "components": [
            {"id": "GOOD", "name": "Good One"},
            {"id": "", "name": "Missing id"},        # dropped
            {"name": "No id"},                        # dropped
            {"id": "NONAME"},                         # dropped
        ],
        "relationships": [],
    })
    plan = _plan(OutputType.DIAGRAM_STRUCTURAL)
    trace = rz.reason(plan, Evidence(chunks=_chunks(), data_hits=[]))
    assert trace.scaffold is not None
    ids = [c["id"] for c in trace.scaffold["components"]]
    assert ids == ["GOOD"]


def test_structural_parse_drops_relationships_missing_verb(fake_llm):
    fake_llm({
        "summary": "x",
        "components": [{"id": "A", "name": "A"}],
        "relationships": [
            {"from": "A", "to": "B", "verb": "feeds"},   # kept
            {"from": "A", "to": "B"},                      # dropped — no verb
            {"from": "", "to": "B", "verb": "x"},          # dropped — blank from
        ],
    })
    plan = _plan(OutputType.DIAGRAM_STRUCTURAL)
    trace = rz.reason(plan, Evidence(chunks=_chunks(), data_hits=[]))
    assert trace.scaffold is not None
    assert len(trace.scaffold["relationships"]) == 1
    assert trace.scaffold["relationships"][0]["verb"] == "feeds"


def test_spatial_parse_drops_entities_missing_position(fake_llm):
    fake_llm({
        "summary": "x",
        "frame": "workpiece at origin",
        "entities": [
            {"id": "W", "name": "Workpiece", "position_described": "at y=250"},
            {"id": "G", "name": "Gun"},                       # dropped — no position
            {"id": "", "name": "No id", "position_described": "somewhere"},  # dropped
        ],
        "constraints": ["15°", "", None, "1/2 in"],
    })
    plan = _plan(OutputType.DIAGRAM_SPATIAL)
    trace = rz.reason(plan, Evidence(chunks=_chunks(), data_hits=[]))
    assert trace.scaffold is not None
    assert len(trace.scaffold["entities"]) == 1
    assert trace.scaffold["entities"][0]["id"] == "W"
    # Non-string / blank constraints are filtered.
    assert trace.scaffold["constraints"] == ["15°", "1/2 in"]


# ── to_hint() renders the REASONING_SCAFFOLD block ─────────────────────────

def test_structural_trace_renders_scaffold_hint():
    t = rz.ReasoningTrace(
        summary="feeder topology",
        scaffold_schema="structural",
        scaffold={
            "components": [
                {"id": "PS", "name": "Power Source", "role": "DC"},
                {"id": "WF", "name": "Wire Feeder", "role": ""},
            ],
            "relationships": [{"from": "PS", "to": "WF", "verb": "feeds"}],
            "ordering_rationale": "Power first",
        },
        source="llm",
    )
    hint = t.to_hint()
    assert hint.startswith("REASONING_SCAFFOLD: structural")
    assert "COMPONENTS:" in hint
    assert "PS: Power Source — DC" in hint
    assert "RELATIONSHIPS:" in hint
    assert "PS --|feeds|--> WF" in hint
    assert "RATIONALE: Power first" in hint


def test_spatial_trace_renders_scaffold_hint():
    t = rz.ReasoningTrace(
        summary="gun held at 15°",
        scaffold_schema="spatial",
        scaffold={
            "frame": "workpiece at origin",
            "entities": [
                {"id": "GN", "name": "Gun",
                 "position_described": "15° from vertical",
                 "geometric_role": "electrode holder"},
            ],
            "constraints": ["15° push angle"],
        },
        source="llm",
    )
    hint = t.to_hint()
    assert hint.startswith("REASONING_SCAFFOLD: spatial")
    assert "FRAME: workpiece at origin" in hint
    assert "ENTITIES:" in hint
    assert "GN: Gun @ 15° from vertical (electrode holder)" in hint
    assert "CONSTRAINTS:" in hint
    assert "15° push angle" in hint


def test_default_trace_still_renders_legacy_reasoning_header():
    t = rz.ReasoningTrace(
        summary="emphasise amps",
        key_points=["amps"],
        source="llm",
    )
    hint = t.to_hint()
    assert hint.startswith("REASONING: emphasise amps")
    assert "KEY_POINTS:" in hint
    assert "REASONING_SCAFFOLD" not in hint


def test_scaffold_makes_trace_nonempty_even_without_summary():
    """A structural scaffold with components but an empty summary is
    still useful — ``is_empty`` must not treat it as a skip."""
    t = rz.ReasoningTrace(
        scaffold_schema="structural",
        scaffold={"components": [{"id": "A", "name": "A"}], "relationships": []},
        source="llm",
    )
    assert t.is_empty is False


# ── Orchestrator forwards scaffold through the TOKEN event ─────────────────

@pytest.fixture(autouse=True)
def _enable_verifier(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "VERIFIER_ENABLED", True)
    monkeypatch.setattr(cfg, "VERIFIER_MAX_REDOS", 1)
    monkeypatch.setattr(cfg, "AGENT_CACHE_ENABLED", False)
    yield


@pytest.fixture(autouse=True)
def _fresh_caches():
    _cache.set_client_for_tests(None)
    _cache.clear_all_for_tests()
    _circuit_breaker.set_breaker_for_tests(None)
    yield
    _cache.set_client_for_tests(None)
    _circuit_breaker.set_breaker_for_tests(None)


@pytest.fixture
def fat_retrieve(monkeypatch):
    """Enough strong chunks that is_thin() returns False."""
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


def test_orchestrator_forwards_structural_scaffold_into_token_event(
    fat_retrieve, fake_llm,
):
    def _fn(system, user, tool, **kw):
        if tool["name"] == "submit_reasoning_structural":
            return {
                "summary": "topology of the wire feeder chain",
                "components": [
                    {"id": "PS", "name": "Power Source"},
                    {"id": "WF", "name": "Wire Feeder"},
                ],
                "relationships": [
                    {"from": "PS", "to": "WF", "verb": "feeds"},
                ],
                "ordering_rationale": "",
            }
        # Responder tool — return a plausible grounded response.
        return {
            "answer_text": "The wire feeder is fed from the power source.",
            "citations": [{"page": 7, "section": "Setup", "chunk_id": "c0"}],
            "artifact_payload": {"content": "graph LR; PS-->|feeds|WF"},
            "safety_notes": [],
            "confidence_band": "high",
            "unresolved": [],
        }

    fake_llm(_fn)
    result = orch.run_turn(
        "How is the wire feeder connected to the power source?",
        document_id="d", session_id="s-scaffold-1",
    )
    reasoning_tokens = [
        e for e in result.events
        if e.type == EventType.TOKEN and e.payload.get("stage") == "reasoning"
    ]
    assert len(reasoning_tokens) == 1
    p = reasoning_tokens[0].payload
    assert p["scaffold_schema"] == "structural"
    assert p["scaffold"] is not None
    assert len(p["scaffold"]["components"]) == 2
    assert p["scaffold"]["relationships"][0]["verb"] == "feeds"
