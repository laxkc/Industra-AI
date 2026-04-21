"""Phase Z-5 — ``diagram_connection.md`` skill markdown.

Pins:
  * the skill loader discovers the file and parses the standard
    frontmatter (intent / preferred_output / token_cap / version);
  * the v2 fields (``spec_required``, ``min_spec_confidence``,
    ``fallback_skill``) are declared in the frontmatter so a future
    loader extension can pick them up automatically;
  * the rendering contract (no subgraph, no styling, spec-verbatim)
    is named in the body — a scan test, not a full prompt check.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.agents import _skills


_SKILL_PATH = Path(__file__).resolve().parents[3] / "app" / "skills" / "diagram_connection.md"


# ── File exists ────────────────────────────────────────────────────────────

def test_skill_file_exists():
    assert _SKILL_PATH.exists(), f"missing: {_SKILL_PATH}"


# ── Loader integration ────────────────────────────────────────────────────

def test_skill_loader_discovers_connection_skill():
    by_name = {s.filename: s for s in _skills.list_skills()}
    assert "diagram_connection.md" in by_name


def test_skill_loader_parses_known_frontmatter_fields():
    by_name = {s.filename: s for s in _skills.list_skills()}
    s = by_name["diagram_connection.md"]
    assert s.intent == "setup"
    assert s.preferred_output == "diagram_structural"
    assert s.token_cap == 500
    assert s.version == 1


def test_skill_body_contains_no_frontmatter():
    """``body_markdown`` must be the text AFTER the fence — the
    responder's prompt renderer injects the body verbatim, so a leak
    of raw ``---`` blocks would confuse Claude."""
    by_name = {s.filename: s for s in _skills.list_skills()}
    body = by_name["diagram_connection.md"].body_markdown
    assert not body.lstrip().startswith("---")


# ── Frontmatter v2 fields present ─────────────────────────────────────────

def test_frontmatter_declares_spec_v2_fields():
    """The loader doesn't yet expose these as structured fields
    (they live on RuleContract today), but the skill markdown must
    still declare them so future maintainers have the contract in
    one place."""
    raw = _SKILL_PATH.read_text()
    # Frontmatter comes first — scan just the header.
    header, _, _ = raw.partition("---\n# ")
    assert "spec_required: true" in header
    assert "min_spec_confidence: 0.7" in header
    assert "fallback_skill: diagram_structural.md" in header
    assert "generative_grounding: hard" in header


# ── Body contract clauses ─────────────────────────────────────────────────

def test_body_calls_out_spec_as_contract():
    by_name = {s.filename: s for s in _skills.list_skills()}
    body = by_name["diagram_connection.md"].body_markdown
    assert "DiagramSpec" in body
    # Anti-invention rule — this exact phrase is what we rely on for
    # the spec-grounded invariant (Z-7 verifier).
    assert "Do NOT" in body or "do not" in body.lower()


def test_body_prescribes_canonical_mermaid_shape():
    by_name = {s.filename: s for s in _skills.list_skills()}
    body = by_name["diagram_connection.md"].body_markdown
    assert "graph LR" in body
    # Rejects the common "wrap in {mermaid: ...}" miss.
    assert '{"content"' in body


def test_body_names_fallback_behaviour():
    by_name = {s.filename: s for s in _skills.list_skills()}
    body = by_name["diagram_connection.md"].body_markdown
    assert "diagram_structural.md" in body
    assert "min_spec_confidence" in body.lower() or "confidence" in body.lower()


# ── Contract ↔ markdown drift guard ───────────────────────────────────────

def test_contract_and_frontmatter_min_confidence_agree():
    """The responder reads ``min_spec_confidence`` off the rule
    contract (Z-3).  The skill markdown documents the same value.
    If they drift, one side is lying to maintainers — fail loudly."""
    from app.agents.output_agent import contract_for
    c = contract_for("diagram.connection")
    raw = _SKILL_PATH.read_text()
    # Extract the frontmatter value and compare.
    for line in raw.splitlines():
        if line.startswith("min_spec_confidence:"):
            declared = float(line.split(":", 1)[1].strip())
            assert declared == c.min_spec_confidence, (
                f"frontmatter {declared} vs contract {c.min_spec_confidence}"
            )
            return
    pytest.fail("min_spec_confidence line not found in frontmatter")


def test_contract_and_frontmatter_fallback_skill_agree():
    from app.agents.output_agent import contract_for
    c = contract_for("diagram.connection")
    raw = _SKILL_PATH.read_text()
    for line in raw.splitlines():
        if line.startswith("fallback_skill:"):
            declared = line.split(":", 1)[1].strip()
            assert declared == c.fallback_skill
            return
    pytest.fail("fallback_skill line not found in frontmatter")
