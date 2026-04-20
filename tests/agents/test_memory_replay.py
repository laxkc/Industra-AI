"""Phase Y-12 — reproducibility snapshot carries memory versions;
retention helper evicts rows older than TTL.

The snapshot's ``memory.versions_read`` map pins the exact namespace
versions the planner / reasoner saw.  A replay against the same
store must see the same versions — otherwise an asynchronous write
between live and replay would silently change the answer.

Retention (``purge_expired``) is the ops half of Y-12: privacy says
memory shouldn't linger forever, so rows older than
``SESSION_MEMORY_TTL_DAYS`` age out without manual intervention.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.agents import _memory, _reproducibility as rep
from app.agents._memory import MemorySnapshot, NamespaceEntry


# ── snapshot(memory=...) ───────────────────────────────────────────────────

def test_snapshot_omits_versions_when_memory_is_none():
    snap = rep.snapshot()
    assert "memory" in snap
    assert snap["memory"] == {"versions_read": {}}


def test_snapshot_records_namespace_versions():
    mem = MemorySnapshot(
        session_id="s-rep",
        namespaces={
            "session_state":    NamespaceEntry(content={"last_intent": "setup"}, version=3),
            "document_context": NamespaceEntry(content={"current_document_id": "d1"}, version=1),
        },
    )
    snap = rep.snapshot(mem)
    assert snap["memory"]["versions_read"] == {
        "session_state":    3,
        "document_context": 1,
    }


def test_snapshot_versions_read_is_empty_for_empty_snapshot():
    mem = MemorySnapshot(session_id="s-empty", namespaces={})
    snap = rep.snapshot(mem)
    assert snap["memory"]["versions_read"] == {}


def test_memory_versions_read_helper_handles_none():
    """The helper is a public seam — a future DB backend that returns
    a bare MemorySnapshot(None) shouldn't crash the snapshot path."""
    assert rep.memory_versions_read(None) == {}
    assert rep.memory_versions_read(MemorySnapshot(session_id="x", namespaces={})) == {}


# ── Retention (purge_expired) ──────────────────────────────────────────────

def test_purge_expired_evicts_only_rows_older_than_ttl(monkeypatch):
    """TTL = 30 days → rows updated 31 days ago are purged, newer ones
    kept.  Simulate the age gap by hand-editing ``updated_at_iso`` on
    the in-memory backend, since the fixture wallclock is always
    "now"."""
    _memory.clear_all_for_tests()
    _memory.insert("s-old", "session_state", {"last_intent": "setup"})
    _memory.insert("s-new", "session_state", {"last_intent": "duty_cycle"})

    # Age s-old's row by 40 days.
    old_iso = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat(timespec="milliseconds")
    client = _memory._get_client()
    key = ("s-old", "session_state")
    row = client._rows[key]
    client._rows[key] = _memory.NamespaceEntry(
        content=row.content, version=row.version, updated_at_iso=old_iso,
    )

    n = _memory.purge_expired(ttl_days=30)
    assert n == 1

    # s-old gone, s-new kept.
    assert _memory.read("s-old", "session_state") is None
    assert _memory.read("s-new", "session_state") is not None


def test_purge_expired_noop_when_ttl_zero():
    """TTL ≤ 0 means "no retention" — a safety value ops can flip to
    disable purges during an incident without code changes."""
    _memory.clear_all_for_tests()
    _memory.insert("s", "session_state", {"last_intent": "setup"})
    assert _memory.purge_expired(ttl_days=0) == 0
    assert _memory.read("s", "session_state") is not None


def test_purge_expired_reads_default_ttl_from_config(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "SESSION_MEMORY_TTL_DAYS", 1)
    _memory.clear_all_for_tests()
    _memory.insert("s-today", "session_state", {"last_intent": "setup"})

    # Nothing to purge (row is fresh, TTL is 1d).
    n = _memory.purge_expired()
    assert n == 0
    assert _memory.read("s-today", "session_state") is not None


def test_purge_expired_skips_rows_without_updated_at():
    """Defensive — an in-memory row built by a test fixture with
    ``updated_at_iso=None`` shouldn't crash the purge pass; it just
    survives (no timestamp → can't age out)."""
    _memory.clear_all_for_tests()
    client = _memory._get_client()
    client._rows[("s-notime", "session_state")] = _memory.NamespaceEntry(
        content={"last_intent": "setup"}, version=1, updated_at_iso=None,
    )
    n = _memory.purge_expired(ttl_days=1)
    assert n == 0
    assert _memory.read("s-notime", "session_state") is not None
