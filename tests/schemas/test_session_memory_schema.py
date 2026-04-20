"""Phase Y-1 — session_memory pydantic schemas + size-cap contract.

Pins the typed content shape for each namespace and the namespace
registry.  A future Phase Y step that widens (or corrupts) a
namespace will fail here first, before the memory API touches prod.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from app.schemas.session_memory import (
    DocumentContextContent,
    MAX_CONTENT_BYTES,
    NAMESPACE_MODELS,
    NAMESPACES,
    SessionStateContent,
    UserContextContent,
    model_for,
)


# ── Registry ────────────────────────────────────────────────────────────────

def test_namespace_registry_covers_three_names():
    assert set(NAMESPACES) == {"session_state", "document_context", "user_context"}
    assert set(NAMESPACE_MODELS.keys()) == set(NAMESPACES)


def test_model_for_returns_none_on_unknown_namespace():
    assert model_for("nonsense") is None
    assert model_for("") is None


def test_model_for_returns_the_correct_class():
    assert model_for("session_state") is SessionStateContent
    assert model_for("document_context") is DocumentContextContent
    assert model_for("user_context") is UserContextContent


# ── SessionStateContent ─────────────────────────────────────────────────────

def test_session_state_defaults_are_empty():
    s = SessionStateContent()
    assert s.last_intent is None
    assert s.last_parameters == {}
    assert s.recent_topics == []
    assert s.recent_rules == []
    assert s.turn_count == 0
    assert s.last_artifact_accepted is True


def test_session_state_roundtrip_with_parameters():
    s = SessionStateContent(
        last_intent="setup",
        last_matched_rule="setup.for_material",
        last_output_type="configurator",
        last_skill="setup.md",
        last_parameters={"process": "MIG", "material": "mild_steel"},
        recent_topics=["welding setup", "wire feed"],
        recent_rules=["setup.for_material", "troubleshooting.symptom"],
        turn_count=3,
    )
    blob = s.model_dump_json()
    restored = SessionStateContent.model_validate_json(blob)
    assert restored == s


def test_recent_topics_capped_at_five():
    """Rolling windows keep the content compact; older entries evicted."""
    topics = [f"topic-{i}" for i in range(10)]
    s = SessionStateContent(recent_topics=topics)
    assert len(s.recent_topics) == 5
    # Most-recent kept.
    assert s.recent_topics == [f"topic-{i}" for i in range(5, 10)]


def test_recent_rules_capped_at_five():
    rules = [f"rule.{i}" for i in range(8)]
    s = SessionStateContent(recent_rules=rules)
    assert len(s.recent_rules) == 5
    assert s.recent_rules == [f"rule.{i}" for i in range(3, 8)]


def test_session_state_accepts_datetime_for_last_updated():
    now = datetime.now(timezone.utc)
    s = SessionStateContent(last_updated=now)
    assert s.last_updated == now


# ── DocumentContextContent ──────────────────────────────────────────────────

def test_document_context_roundtrip():
    d = DocumentContextContent(
        current_document_id="doc-123",
        document_name="OmniPro 220 Manual",
        last_used=datetime.now(timezone.utc),
        chunk_count_at_scope=42,
    )
    restored = DocumentContextContent.model_validate_json(d.model_dump_json())
    assert restored.current_document_id == "doc-123"
    assert restored.chunk_count_at_scope == 42


def test_document_context_defaults_are_empty():
    d = DocumentContextContent()
    assert d.current_document_id is None
    assert d.chunk_count_at_scope == 0


# ── UserContextContent ─────────────────────────────────────────────────────

def test_user_context_roundtrip():
    u = UserContextContent(
        process_affinity="TIG",
        artifact_preference="flowchart",
        verbosity_preference="brief",
        detected_from_n_turns=7,
    )
    restored = UserContextContent.model_validate_json(u.model_dump_json())
    assert restored == u


def test_user_context_verbosity_restricted_to_known_values():
    """Typed verbosity — invalid value rejected by pydantic."""
    with pytest.raises(Exception):
        UserContextContent(verbosity_preference="supersonic")  # type: ignore[arg-type]


def test_user_context_defaults_are_empty():
    u = UserContextContent()
    assert u.process_affinity is None
    assert u.verbosity_preference is None
    assert u.detected_from_n_turns == 0


# ── Size-cap contract ─────────────────────────────────────────────────────

def test_max_content_bytes_is_four_kb():
    """Memory writes over this budget are rejected by the API (Y-2).
    Pinning the constant here so future refactors don't silently
    bloat row sizes."""
    assert MAX_CONTENT_BYTES == 4096


def test_populated_session_state_fits_under_cap():
    """Sanity: a realistic, fully-populated session_state fits well
    within the cap with room for growth."""
    s = SessionStateContent(
        last_intent="setup",
        last_matched_rule="setup.for_material",
        last_output_type="configurator",
        last_skill="setup.md",
        last_parameters={
            "process": "MIG",
            "material": "mild_steel",
            "thickness": "1/4_inch",
            "voltage": "240VAC",
        },
        recent_topics=["topic " + str(i) for i in range(5)],
        recent_rules=["rule.x" for _ in range(5)],
        turn_count=99,
        last_artifact_accepted=True,
        last_updated=datetime.now(timezone.utc),
    )
    encoded = s.model_dump_json()
    assert len(encoded.encode("utf-8")) < MAX_CONTENT_BYTES // 2
