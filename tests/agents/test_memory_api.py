"""Phase Y-2 — memory API module tests.

Covers the public surface + the three classes of failure paths the
orchestrator + reasoner will trigger:

  * happy-path writes / reads / patches / clears.
  * boundary rejection: unknown namespace, invalid content, size cap.
  * isolation: writes to one session never leak into another.
  * reads on empty / missing rows return ``None`` / empty snapshot.
"""

from __future__ import annotations

import pytest

from app.agents import _memory
from app.schemas.session_memory import MAX_CONTENT_BYTES


@pytest.fixture(autouse=True)
def fresh_backend():
    _memory.clear_all_for_tests()
    yield
    _memory.clear_all_for_tests()


# ── view / read — empty cases ──────────────────────────────────────────────

def test_view_empty_session_returns_empty_snapshot():
    s = _memory.view("s1")
    assert s.is_empty
    assert s.session_state is None
    assert s.document_context is None
    assert s.user_context is None


def test_view_none_session_returns_empty_snapshot():
    s = _memory.view(None)
    assert s.is_empty


def test_read_missing_returns_none():
    assert _memory.read("s1", "session_state") is None


def test_read_none_session_returns_none():
    assert _memory.read(None, "session_state") is None


# ── insert / read round-trip ───────────────────────────────────────────────

def test_insert_then_read_session_state():
    _memory.insert("s1", "session_state", {
        "last_intent": "setup",
        "last_matched_rule": "setup.first_time",
        "last_parameters": {"process": "MIG"},
        "turn_count": 1,
    })
    content = _memory.read("s1", "session_state")
    assert content is not None
    assert content["last_intent"] == "setup"
    assert content["last_parameters"] == {"process": "MIG"}


def test_insert_bumps_version_on_replace():
    entry1 = _memory.insert("s1", "session_state", {"turn_count": 1})
    entry2 = _memory.insert("s1", "session_state", {"turn_count": 2})
    assert entry2.version == entry1.version + 1


def test_view_aggregates_all_namespaces():
    _memory.insert("s1", "session_state", {"turn_count": 3})
    _memory.insert("s1", "document_context", {"current_document_id": "doc-1"})
    s = _memory.view("s1")
    assert s.session_state is not None
    assert s.session_state["turn_count"] == 3
    assert s.document_context is not None
    assert s.document_context["current_document_id"] == "doc-1"
    assert s.user_context is None


# ── Namespace validation ────────────────────────────────────────────────────

def test_insert_rejects_unknown_namespace():
    with pytest.raises(_memory.MemoryWriteError):
        _memory.insert("s1", "not_a_real_namespace", {})


def test_read_rejects_unknown_namespace():
    with pytest.raises(_memory.MemoryWriteError):
        _memory.read("s1", "bogus")


def test_insert_rejects_session_id_none():
    with pytest.raises(_memory.MemoryWriteError):
        _memory.insert(None, "session_state", {})


# ── Content validation ──────────────────────────────────────────────────────

def test_insert_rejects_invalid_verbosity():
    with pytest.raises(_memory.MemoryWriteError):
        _memory.insert("s1", "user_context", {"verbosity_preference": "lightning"})


def test_insert_canonicalises_content_via_pydantic():
    """Rolling-window caps (5 items) enforced by the pydantic
    validators survive into the stored content — ``recent_topics``
    with 10 entries comes out at 5."""
    _memory.insert("s1", "session_state", {
        "recent_topics": [f"topic-{i}" for i in range(10)],
    })
    content = _memory.read("s1", "session_state")
    assert content is not None
    assert len(content["recent_topics"]) == 5


# ── Size cap ────────────────────────────────────────────────────────────────

def test_insert_rejects_oversize_content():
    """Runaway content (e.g. a misuse that crams unbounded text into
    a free-form field) is rejected at the API boundary before
    reaching the DB."""
    giant = "x" * (MAX_CONTENT_BYTES + 100)
    with pytest.raises(_memory.MemoryWriteError):
        _memory.insert("s1", "document_context", {
            "current_document_id": giant,
        })


# ── patch — deep-merge ──────────────────────────────────────────────────────

def test_patch_merges_with_existing_content():
    _memory.insert("s1", "session_state", {
        "last_intent": "setup",
        "last_parameters": {"process": "MIG"},
    })
    _memory.patch("s1", "session_state", {
        "last_parameters": {"material": "mild_steel"},
        "turn_count": 2,
    })
    content = _memory.read("s1", "session_state")
    assert content is not None
    # Top-level fields merged.
    assert content["last_intent"] == "setup"
    assert content["turn_count"] == 2
    # Nested dict deep-merged.
    assert content["last_parameters"]["process"] == "MIG"
    assert content["last_parameters"]["material"] == "mild_steel"


def test_patch_on_empty_namespace_behaves_like_insert():
    _memory.patch("s1", "document_context", {
        "current_document_id": "doc-a",
    })
    content = _memory.read("s1", "document_context")
    assert content is not None
    assert content["current_document_id"] == "doc-a"


def test_patch_replaces_lists_not_concatenates():
    """Lists are REPLACED by patch, not appended to — callers that
    want rolling-window behavior build the combined list themselves
    and pass the full value."""
    _memory.insert("s1", "session_state", {
        "recent_topics": ["a", "b"],
    })
    _memory.patch("s1", "session_state", {
        "recent_topics": ["c"],
    })
    content = _memory.read("s1", "session_state")
    assert content is not None
    assert content["recent_topics"] == ["c"]


# ── delete / clear ──────────────────────────────────────────────────────────

def test_delete_removes_one_namespace():
    _memory.insert("s1", "session_state", {"turn_count": 1})
    _memory.insert("s1", "document_context", {"current_document_id": "doc-a"})
    removed = _memory.delete("s1", "session_state")
    assert removed is True
    assert _memory.read("s1", "session_state") is None
    # Other namespace untouched.
    assert _memory.read("s1", "document_context") is not None


def test_delete_missing_returns_false():
    assert _memory.delete("s1", "session_state") is False


def test_clear_drops_every_namespace_for_session():
    _memory.insert("s1", "session_state", {"turn_count": 1})
    _memory.insert("s1", "document_context", {"current_document_id": "doc-a"})
    count = _memory.clear("s1")
    assert count == 2
    assert _memory.view("s1").is_empty


def test_clear_none_session_returns_zero():
    assert _memory.clear(None) == 0


# ── Cross-session isolation ────────────────────────────────────────────────

def test_writes_to_one_session_never_leak_into_another():
    _memory.insert("s-alpha", "session_state", {"last_intent": "setup"})
    _memory.insert("s-beta", "session_state", {"last_intent": "safety"})
    a = _memory.read("s-alpha", "session_state")
    b = _memory.read("s-beta", "session_state")
    assert a["last_intent"] == "setup"
    assert b["last_intent"] == "safety"
    # And clearing one doesn't touch the other.
    _memory.clear("s-alpha")
    assert _memory.view("s-alpha").is_empty
    assert _memory.read("s-beta", "session_state")["last_intent"] == "safety"


def test_read_returns_a_copy_not_a_live_reference():
    """Mutating the result of a read must not corrupt the backend."""
    _memory.insert("s1", "session_state", {"turn_count": 1})
    first = _memory.read("s1", "session_state")
    first["turn_count"] = 99  # type: ignore[index]
    # Re-read; backend is unchanged.
    second = _memory.read("s1", "session_state")
    assert second["turn_count"] == 1


# ── Snapshot accessors ─────────────────────────────────────────────────────

def test_snapshot_is_empty_property():
    assert _memory.view("s-empty").is_empty is True
    _memory.insert("s-full", "session_state", {"turn_count": 1})
    assert _memory.view("s-full").is_empty is False
