"""Phase S regression — the responder passes the planner's
``output_type`` + ``intent`` into the LLM user message and parses
artifact-only responses without forcing the fallback path.

Without these changes the "step-by-step flowchart for setting up the
welder" prompt went through the setup.md skill (configurator-shaped
prompt) but with ``OutputType.FLOWCHART`` — Claude produced a
Mermaid artifact with an empty ``answer_text``, ``_parse_tool_output``
rejected it, and the user saw the responder's canned fallback.
"""

from __future__ import annotations

from app.agents import _llm
from app.agents import responder as _responder
from app.agents.responder import (
    _parse_tool_output,
    _render_output_shape_directive,
    render_evidence_block,
)
from app.schemas.agent import (
    Evidence,
    EvidenceChunk,
    Intent,
    OutputType,
    Plan,
)


# ── _render_output_shape_directive: per-OutputType copy ─────────────────────

def test_directive_flowchart_instructs_single_canonical_shape():
    """Phase T tightens the directive to the single canonical shape:
    ``artifact_payload = {"content": "flowchart TD; ..."}``.  The
    ``mermaid`` key is no longer offered as an alternative — it
    caused Claude to wrap the Mermaid string inside a dict and the
    pydantic ``Artifact.content: str`` schema to 500 on reload."""
    text = _render_output_shape_directive(OutputType.FLOWCHART, Intent.SETUP)
    assert "flowchart" in text.lower()
    assert "answer_text" in text.lower()
    assert "OutputType=flowchart" in text
    assert "Intent=setup" in text
    # Canonical shape — one string key called `content`.
    assert '"content"' in text
    # The `mermaid` wrapping key is explicitly discouraged.
    assert "Do NOT use the `mermaid` key" in text


def test_directive_diagram_instructs_single_canonical_shape():
    text = _render_output_shape_directive(OutputType.DIAGRAM, Intent.SETUP)
    assert '"content"' in text
    assert "Do NOT use the `mermaid` key" in text


# ── Phase W-9: per-subtype directives ──────────────────────────────────────

def test_directive_diagram_structural_uses_mermaid_shape():
    """DIAGRAM_STRUCTURAL shares the Mermaid directive with the
    legacy DIAGRAM umbrella (both are topology) — a structural turn
    must see the same graph LR / graph TD guidance."""
    text = _render_output_shape_directive(OutputType.DIAGRAM_STRUCTURAL, Intent.SETUP)
    assert "OutputType=diagram_structural" in text
    assert "graph LR" in text or "graph TD" in text
    assert '"content"' in text


def test_directive_diagram_spatial_uses_svg_shape():
    """DIAGRAM_SPATIAL is inline SVG — the directive must name SVG
    explicitly and forbid external references.  Full sanitiser
    guidance lives in the skill body; the directive covers the
    shape contract."""
    text = _render_output_shape_directive(OutputType.DIAGRAM_SPATIAL, Intent.SETUP)
    assert "OutputType=diagram_spatial" in text
    assert "svg" in text.lower()
    assert "viewBox" in text
    # The directive calls out the scripting / external-href ban so
    # Claude self-corrects before the frontend sanitiser has to.
    assert "script" in text.lower() or "href" in text.lower()


def test_directive_table_instructs_columns_and_rows_shape():
    """Phase U — table directive tells Claude the canonical three-key
    shape (`title`, `columns`, `rows`) and the row-width invariant."""
    text = _render_output_shape_directive(OutputType.TABLE, Intent.SPECS)
    assert "OutputType=table" in text
    assert '"title"' in text
    assert '"columns"' in text
    assert '"rows"' in text
    assert "len(columns)" in text
    # Alternative wrapping shapes the normaliser would log are called
    # out so Claude self-corrects.
    assert "headers" in text
    assert "Do NOT use" in text
    assert "answer_text" in text.lower()


def test_directive_calculator_mentions_data_hits_and_numeric_grounding():
    text = _render_output_shape_directive(OutputType.CALCULATOR, Intent.DUTY_CYCLE)
    assert "artifact_payload" in text.lower()
    # Shape hints include the canonical calculator keys.
    for key in ("duty_cycle_percent", "current_amps"):
        assert key in text, f"expected {key} in calculator directive"


def test_directive_configurator_mentions_machine_controlled_guard():
    text = _render_output_shape_directive(OutputType.CONFIGURATOR, Intent.SETUP)
    assert "machine_controlled" in text.lower()
    assert "never invent a number" in text.lower()


def test_directive_text_has_no_artifact_section():
    text = _render_output_shape_directive(OutputType.TEXT, Intent.GENERAL)
    assert "artifact_payload" in text.lower()
    assert "null" in text.lower()


def test_directive_none_output_type_returns_empty():
    assert _render_output_shape_directive(None, None) == ""


# ── render_evidence_block: directive lands ahead of evidence ───────────────

def test_render_evidence_block_prepends_shape_directive():
    ev = Evidence(
        chunks=[EvidenceChunk(
            chunk_id="c1", chunk_type="text", page_number=30,
            section_heading="Setup", text="Plug the ground clamp.",
            rrf_score=0.3,
        )],
    )
    user_msg = render_evidence_block(
        ev, "Give me a step-by-step flowchart for setting up the welder.",
        output_type=OutputType.FLOWCHART, intent=Intent.SETUP,
    )
    # OUTPUT_SHAPE header must appear before CHUNKS so Claude reads it
    # first.  Otherwise the evidence block dominates and Claude reverts
    # to the skill's default output shape.
    shape_idx = user_msg.index("OUTPUT_SHAPE")
    chunks_idx = user_msg.index("CHUNKS")
    assert shape_idx < chunks_idx


def test_render_evidence_block_without_output_type_is_back_compat():
    """Old call sites that don't pass output_type must keep working —
    the directive is simply omitted, no exception."""
    ev = Evidence(chunks=[])
    msg = render_evidence_block(ev, "Q")
    assert "OUTPUT_SHAPE" not in msg
    assert "QUESTION: Q" in msg


# ── _parse_tool_output: artifact-only responses now accepted ───────────────

def test_parse_accepts_artifact_only_response_with_mermaid():
    """The flowchart case: Claude returns a valid Mermaid artifact and
    leaves ``answer_text`` empty.  Pre-Phase-S this dropped to the
    fallback path; now the parser synthesises a stub summary."""
    raw = {
        "answer_text": "",
        "citations": [{"page": 30, "section": "Setup"}],
        "artifact_payload": {
            "mermaid": "flowchart TD; A[Unbox]-->B[Power]; B-->C[Gas]; C-->D[Ground]",
        },
        "confidence_band": "high",
    }
    resp = _parse_tool_output(raw, skill_filename="setup.md")
    assert resp is not None
    assert resp.artifact_payload is not None
    assert resp.artifact_payload["mermaid"].startswith("flowchart TD")
    # Synthesised stub is non-empty so ``answer_text`` satisfies the
    # Phase-P SSE contract (see ``_response_event_payload``).
    assert len(resp.answer_text) > 0
    assert resp.skill_used == "setup.md"


def test_parse_rejects_when_both_answer_and_artifact_missing():
    """Real parse failure — nothing to render.  Must still reject so
    the responder's retry path can kick in."""
    raw = {
        "answer_text": "",
        "citations": [],
        "confidence_band": "low",
        "artifact_payload": None,
    }
    assert _parse_tool_output(raw, skill_filename="setup.md") is None


def test_parse_prefers_real_answer_text_over_stub():
    """When Claude does write prose, the stub must NOT overwrite it."""
    raw = {
        "answer_text": "Set up the welder in five steps.",
        "citations": [],
        "confidence_band": "high",
        "artifact_payload": {"mermaid": "flowchart TD; A-->B"},
    }
    resp = _parse_tool_output(raw, skill_filename="setup.md")
    assert resp is not None
    assert resp.answer_text == "Set up the welder in five steps."


# ── End-to-end: plan.output_type flows into the LLM call ────────────────────

class _RecordingClient:
    """Minimal _ClientLike that captures the user message passed in."""

    def __init__(self, tool_input: dict):
        self._tool_input = tool_input
        self.calls: list[dict] = []

    def tool_call(self, system, user, tool, **kw):
        self.calls.append({"system": system, "user": user, "tool": tool.get("name")})
        return self._tool_input

    def tool_call_detailed(self, system, user, tool, **kw):
        self.calls.append({"system": system, "user": user, "tool": tool.get("name")})
        return _llm.ToolCallResult(self._tool_input, _llm.TOOL_CALL_OK)


def test_respond_forwards_plan_output_type_into_user_message():
    """The responder must include OUTPUT_SHAPE in the user message so
    Claude knows to produce a Mermaid flowchart for a flowchart-typed
    setup turn — not a configurator."""
    plan = Plan(
        intent=Intent.SETUP,
        output_type=OutputType.FLOWCHART,
        skill="setup.md",
        confidence=0.85,
        tool_calls=[],
        query_expansions=[],
        source="rule",
        raw_question="Give me a step-by-step flowchart for setting up the welder.",
    )
    ev = Evidence(
        chunks=[EvidenceChunk(
            chunk_id="c1", chunk_type="text", page_number=30,
            section_heading="Setup", text="Unbox the welder first.",
            rrf_score=0.3,
        )],
    )
    recorded: list[dict] = []

    class _Client(_RecordingClient):
        pass

    client = _Client({
        "answer_text": "Follow the flowchart.",
        "citations": [{"page": 30, "section": "Setup"}],
        "confidence_band": "high",
        "artifact_payload": {"mermaid": "flowchart TD; A[Unbox]-->B[Power]"},
    })
    _llm.set_client(client)
    try:
        out = _responder.respond(plan, ev)
    finally:
        _llm.set_client(None)

    assert out.skill_used == "setup.md"
    assert out.artifact_payload is not None
    # Every call's user message must mention OUTPUT_SHAPE=flowchart.
    assert client.calls, "LLM was not invoked"
    for c in client.calls:
        assert "OutputType=flowchart" in c["user"], (
            f"user message missing OutputType directive:\n{c['user'][:400]}"
        )
