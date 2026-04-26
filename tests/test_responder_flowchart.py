"""Responder × mermaid_normaliser integration tests.

Mirror of ``test_svg_normaliser_integration.py``.  Covers the wiring
in ``app.responder``:
  * Malformed Mermaid from Claude → normaliser repairs → clean payload
    emitted, no ``error`` event.
  * Unrecoverable Mermaid → one retry with apostrophe-rewrite hint;
    retry succeeds → artifact emitted.
  * Both attempts fail → ``flowchart_generation_failed`` /
    ``mermaid_malformed_unrecoverable`` event emitted.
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
    """Suite-wide opt-in to the flag-gated path."""
    monkeypatch.setattr(_cfg, "MERMAID_NORMALISER_ENABLED", True)


def _mock_pipeline(monkeypatch):
    from app import retrieval as _r
    import app.responder as _resp
    from app.retrieval import RetrievalResult

    # Phase C evidence-reroute: flowchart intent only stays flowchart
    # when a ``steps`` or ``table_troubleshooting`` chunk is in
    # retrieval.  Without it, the reroute flips to ``question`` and
    # the mermaid-specific paths don't fire.
    hits = [
        RetrievalResult(
            chunk_id="tr1", chunk_type="table_troubleshooting", page_number=44,
            section_heading="Troubleshooting",
            text="Problem: wire feed slips. Cause: tension. Solution: adjust.",
            rrf_score=0.95, image_path=None,
            semantic_rank=1, lexical_rank=1,
        ),
        RetrievalResult(
            chunk_id="c1", chunk_type="text", page_number=42,
            section_heading="Troubleshooting",
            text="Wire feed motor runs but wire does not feed properly.",
            rrf_score=0.9, image_path=None,
            semantic_rank=2, lexical_rank=2,
        ),
    ]
    fake = lambda *a, **kw: list(hits)
    monkeypatch.setattr(_r, "retrieve", fake)
    monkeypatch.setattr(_resp, "retrieve", fake)
    monkeypatch.setattr(_resp, "load_history", lambda _sid: [])
    monkeypatch.setattr(_resp, "_document_is_ready", lambda _doc_id: True)


def _call(question: str = "Show troubleshooting as a flowchart"):
    from app.responder import answer_turn
    return answer_turn(
        question=question, session_id="s1", document_id="d1", history=[],
    )


def _errors(result) -> list[dict]:
    return [e for e in result.events if e.get("type") == "error"]


def _artifacts(result) -> list[dict]:
    return [e for e in result.events if e.get("type") == "artifact"]


# ── Mermaid payload builders ────────────────────────────────────────────────

# Bare apostrophe in a node label — today's actual failure mode.
# Plain shape, so the apostrophe is the ONLY repair tag the normaliser
# emits; rules out stadium-shape rejection masking the apostrophe fix.
_MALFORMED_MERMAID = (
    "flowchart TD\n"
    "  start[\"Welding Problem\"] --> q{\"What broke?\"}\n"
    "  q -->|Wire jam| n1[\"Bird's Nest in feeder\"]\n"
    "  q -->|Other| n2[\"Other issue\"]\n"
)

# Truly malformed — unknown declaration typo.  Normaliser bails.
_UNRECOVERABLE_MERMAID = "flowwchart TD\n  a-->b\n  a[\"A\"]\n  b[\"B\"]"

# Well-formed — passes every tier untouched (plain shapes, no apostrophes).
_CLEAN_MERMAID = (
    "flowchart TD\n"
    "  start[\"Welding Problem\"] --> q{\"What broke?\"}\n"
    "  q -->|Wire jam| n1[\"Birds Nest in feeder\"]\n"
    "  q -->|Other| n2[\"Other issue\"]\n"
)


def _flowchart_response(mermaid: str) -> dict:
    return {
        "answer_text":   "Troubleshooting flowchart.",
        "artifact_type": "flowchart",
        "artifact_payload": {"content": mermaid},
        "citations":     [{"page": 42, "section": "Troubleshooting"}],
        "confidence_band": "high",
    }


# ── Case 1 — malformed input gets silently repaired ────────────────────────

def test_malformed_mermaid_is_repaired_no_retry(scripted_client, monkeypatch):
    """Apostrophe-in-label drift → normaliser escapes it Tier-3, no
    retry fires, artifact emitted clean."""
    _mock_pipeline(monkeypatch)
    client = scripted_client([
        {"intent": "flowchart"},
        _flowchart_response(_MALFORMED_MERMAID),
        {"suggestions": ["a", "b"]},
    ])
    result = _call()

    assert _errors(result) == []
    arts = _artifacts(result)
    assert len(arts) == 1
    cleaned = arts[0]["payload"]["artifact"]["content"]
    # Apostrophe replaced with HTML entity; content otherwise intact.
    assert "&apos;" in cleaned
    assert "Bird&apos;s Nest" in cleaned
    assert "'" not in cleaned

    # Exactly one submit_response call — no retry fired.
    responder_calls = [c for c in client.calls if c["tool"] == "submit_response"]
    assert len(responder_calls) == 1


# ── Case 2 — unrecoverable then retry-with-hint succeeds ───────────────────

def test_unrecoverable_triggers_retry_with_hint_then_succeeds(
    scripted_client, monkeypatch,
):
    """Primary returns gibberish declaration → normaliser bails →
    responder fires retry with apostrophe-rewrite hint → retry returns
    a clean Mermaid → artifact emitted."""
    _mock_pipeline(monkeypatch)
    client = scripted_client([
        {"intent": "flowchart"},
        _flowchart_response(_UNRECOVERABLE_MERMAID),  # primary
        _flowchart_response(_CLEAN_MERMAID),          # retry
        {"suggestions": ["a", "b"]},
    ])
    result = _call()

    assert _errors(result) == []
    arts = _artifacts(result)
    assert len(arts) == 1

    responder_calls = [c for c in client.calls if c["tool"] == "submit_response"]
    assert len(responder_calls) == 2

    # Retry's user message must carry SOME normaliser-rejection hint.
    # The exact bullet depends on the failure tag — for ``unknown_declaration``
    # we get the catch-all bullet about labels/shapes; for apostrophe
    # failures we'd get the dedicated "do not" wording.  Either way the
    # framing line ("rejected by the backend normaliser") must appear.
    hint_call = responder_calls[1]
    user_msg = hint_call["user"]
    assert "rejected by the backend normaliser" in user_msg


# ── Case 3 — both attempts fail → structured error ────────────────────────

def test_repeated_malformation_degrades_to_template(
    scripted_client, monkeypatch,
):
    """Primary + retry both unrecoverable → R-5 routes to the Layer-3
    templated fallback instead of emitting a fatal error.  No artifact
    reaches the UI; the user gets a text answer with retrieval bullets
    and low confidence."""
    _mock_pipeline(monkeypatch)
    scripted_client([
        {"intent": "flowchart"},
        _flowchart_response(_UNRECOVERABLE_MERMAID),  # primary
        _flowchart_response(_UNRECOVERABLE_MERMAID),  # retry also fails
    ])
    result = _call()

    assert not _errors(result), "R-5 must degrade to template, not emit error"
    assert result.layer_used == "template"
    assert result.response is not None
    assert result.response.confidence_band == "low"
    assert _artifacts(result) == []


# ── Flag-off regression ────────────────────────────────────────────────────

def test_overview_mode_caps_at_10_nodes(scripted_client, monkeypatch):
    """Broad question (``all symptoms``) → overview mode → cap=10.
    A 12-node flowchart must be rejected and trigger a retry with the
    too-many-nodes hint in the user message."""
    _mock_pipeline(monkeypatch)
    twelve_node = (
        "flowchart TD\n"
        + "\n".join(f'  n{i}["node {i}"]' for i in range(12))
        + "\n"
        + "\n".join(f"  n{i} --> n{i+1}" for i in range(11))
    )
    scripted_client([
        {"intent": "flowchart"},
        _flowchart_response(twelve_node),  # over the overview cap
        _flowchart_response(_CLEAN_MERMAID),
        {"suggestions": ["a", "b"]},
    ])
    result = _call("Show me ALL troubleshooting symptoms as a flowchart")
    assert _errors(result) == []

    # Two responder calls — the cap-enforcement triggered the retry.
    from app import claude as cm
    client = cm._get_client()
    responder_calls = [c for c in client.calls if c["tool"] == "submit_response"]
    assert len(responder_calls) == 2
    # Retry hint must call out the node-count failure specifically.
    hint_msg = responder_calls[1]["user"]
    assert "Too many nodes" in hint_msg or "Cap is 14" in hint_msg


def test_drill_down_mode_allows_12_nodes(scripted_client, monkeypatch):
    """Single-symptom question → drill-down mode → cap=14.  A 12-node
    flowchart that the overview path would reject must pass here."""
    _mock_pipeline(monkeypatch)
    twelve_node = (
        "flowchart TD\n"
        + "\n".join(f'  n{i}["node {i}"]' for i in range(12))
        + "\n"
        + "\n".join(f"  n{i} --> n{i+1}" for i in range(11))
    )
    client = scripted_client([
        {"intent": "flowchart"},
        _flowchart_response(twelve_node),
        {"suggestions": ["a", "b"]},
    ])
    result = _call("Flowchart for porosity in flux-cored welds")
    assert _errors(result) == []

    # Only one responder call — node count was within the drill-down cap.
    responder_calls = [c for c in client.calls if c["tool"] == "submit_response"]
    assert len(responder_calls) == 1


def test_flag_off_preserves_legacy_passthrough(scripted_client, monkeypatch):
    """With ``MERMAID_NORMALISER_ENABLED=0`` the normaliser is skipped
    entirely — malformed Mermaid passes straight through to the
    frontend (legacy behaviour).  Guards against the normaliser
    firing unconditionally."""
    monkeypatch.setattr(_cfg, "MERMAID_NORMALISER_ENABLED", False)
    _mock_pipeline(monkeypatch)
    client = scripted_client([
        {"intent": "flowchart"},
        _flowchart_response(_MALFORMED_MERMAID),
        {"suggestions": ["a", "b"]},
    ])
    _call()

    # Only one submit_response — no normaliser retry fired.
    responder_calls = [c for c in client.calls if c["tool"] == "submit_response"]
    assert len(responder_calls) == 1
    assert all("apostrophe" not in c["user"].lower() for c in responder_calls)
