"""Phase Y-12 — privacy endpoints for session memory.

Two routes, both session-scoped:

* ``GET  /sessions/{id}/memory``  — returns the current snapshot
  (empty dict when nothing's been written, without asserting the
  session exists — an honest "no memory here" answer is safer than
  a 404 that leaks the session-registry).
* ``DELETE /sessions/{id}/memory`` — wipes every namespace and
  returns the row count.  Idempotent.

These tests build a minimal FastAPI app that only mounts the sessions
router — no DB, no middleware — because the memory endpoints delegate
entirely to ``_memory`` (no SQL) and we don't want Postgres in unit
tests.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents import _memory
from app.routers.sessions import router as sessions_router


@pytest.fixture
def client() -> TestClient:
    _memory.clear_all_for_tests()
    app = FastAPI()
    app.include_router(sessions_router)
    return TestClient(app)


# ── GET ────────────────────────────────────────────────────────────────────

def test_get_memory_empty_returns_empty_namespaces_dict(client: TestClient):
    r = client.get("/sessions/s-empty/memory")
    assert r.status_code == 200
    body = r.json()
    assert body == {"session_id": "s-empty", "namespaces": {}}


def test_get_memory_returns_written_namespaces(client: TestClient):
    _memory.insert("s-g", "session_state", {"last_intent": "setup"})
    _memory.insert("s-g", "document_context", {"current_document_id": "d1"})

    r = client.get("/sessions/s-g/memory")
    assert r.status_code == 200
    body = r.json()
    assert body["session_id"] == "s-g"
    ns = body["namespaces"]
    assert set(ns.keys()) == {"session_state", "document_context"}
    # Pydantic fills in schema defaults on insert, so assert
    # containment rather than equality.
    assert ns["session_state"]["content"]["last_intent"] == "setup"
    assert ns["session_state"]["version"] == 1
    assert ns["session_state"]["updated_at"] is not None
    assert ns["document_context"]["content"]["current_document_id"] == "d1"


def test_get_memory_is_session_scoped(client: TestClient):
    """Reading s-A must not leak s-B's rows — the primary Layer-1
    isolation invariant the v2 plan guarantees."""
    _memory.insert("s-A", "session_state", {"last_intent": "setup"})
    _memory.insert("s-B", "session_state", {"last_intent": "duty_cycle"})

    body = client.get("/sessions/s-A/memory").json()
    assert body["namespaces"]["session_state"]["content"]["last_intent"] == "setup"

    body = client.get("/sessions/s-B/memory").json()
    assert body["namespaces"]["session_state"]["content"]["last_intent"] == "duty_cycle"


def test_get_memory_version_increments_across_patches(client: TestClient):
    _memory.insert("s-v", "session_state", {"last_intent": "setup"})
    _memory.patch("s-v", "session_state", {"turn_count": 2})

    body = client.get("/sessions/s-v/memory").json()
    entry = body["namespaces"]["session_state"]
    assert entry["version"] == 2
    assert entry["content"]["last_intent"] == "setup"
    assert entry["content"]["turn_count"] == 2


# ── DELETE ─────────────────────────────────────────────────────────────────

def test_delete_memory_wipes_all_namespaces(client: TestClient):
    _memory.insert("s-d", "session_state", {"last_intent": "setup"})
    _memory.insert("s-d", "document_context", {"current_document_id": "d1"})

    r = client.delete("/sessions/s-d/memory")
    assert r.status_code == 200
    body = r.json()
    assert body == {"session_id": "s-d", "cleared": 2}

    # Follow-up GET sees nothing.
    after = client.get("/sessions/s-d/memory").json()
    assert after["namespaces"] == {}


def test_delete_memory_is_idempotent(client: TestClient):
    """Calling DELETE on a session that never had memory returns
    ``cleared=0`` rather than 404.  The honest "nothing to clear"
    signal matches the GET behavior and keeps the API forgiving."""
    r = client.delete("/sessions/s-none/memory")
    assert r.status_code == 200
    assert r.json() == {"session_id": "s-none", "cleared": 0}

    # Second DELETE — still 0.
    r2 = client.delete("/sessions/s-none/memory")
    assert r2.status_code == 200
    assert r2.json() == {"session_id": "s-none", "cleared": 0}


def test_delete_memory_scoped_to_target_session(client: TestClient):
    """Deleting s-X must NOT touch s-Y — the same Layer-1 scope
    invariant the GET test pins, but for the destructive path."""
    _memory.insert("s-X", "session_state", {"last_intent": "setup"})
    _memory.insert("s-Y", "session_state", {"last_intent": "duty_cycle"})

    r = client.delete("/sessions/s-X/memory")
    assert r.json() == {"session_id": "s-X", "cleared": 1}

    # s-Y untouched.
    body = client.get("/sessions/s-Y/memory").json()
    assert body["namespaces"]["session_state"]["content"]["last_intent"] == "duty_cycle"


# ── Phase Y-8 integration — query_stream accepts empty document_ids ────────

def test_query_stream_does_not_reject_empty_document_ids():
    """Regression: before the fix, the SSE handler rejected empty
    ``document_ids`` with 400 *before* the orchestrator ran — making
    Y-8's memory-based document_id backfill unreachable from the
    HTTP surface.  Pin the contract at source level so a future edit
    that re-introduces the eager validator trips the test."""
    import inspect
    from app.routers import sessions as _sessions_mod
    src = inspect.getsource(_sessions_mod.orchestrator_stream_query)
    # The old blocking guard must not reappear.
    assert "At least one document_id is required" not in src, (
        "The router is rejecting empty document_ids again — this "
        "breaks Y-8 memory-based document_id backfill."
    )
    # The new ternary passes through to the orchestrator.
    assert "body.document_ids[0] if body.document_ids else None" in src, (
        "The router no longer hands document_id=None to the "
        "orchestrator on empty document_ids — Y-8 backfill cannot fire."
    )
