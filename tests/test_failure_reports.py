"""Unit tests for app.services.failure_reports — service layer only.

The service talks to Postgres via ``get_db``; we stub that out with an
in-memory fake so the whole suite stays offline.
"""

from __future__ import annotations

import re
import sys
import types
from dataclasses import dataclass, field
from datetime import datetime, timezone

import pytest


# ── In-memory DB stub ───────────────────────────────────────────────────────

@dataclass
class _FakeTable:
    rows: list[dict] = field(default_factory=list)


class _FakeConn:
    """Minimal subset of psycopg connection our service uses."""

    def __init__(self, tables: dict[str, _FakeTable]):
        self.tables = tables
        self.last_result: list[dict] = []

    def execute(self, sql: str, params: tuple = ()) -> "_FakeConn":
        sql_norm = " ".join(sql.strip().split())
        if sql_norm.upper().startswith("INSERT INTO FAILURE_REPORTS"):
            self._insert(params)
            self.last_result = []
        elif sql_norm.upper().startswith("SELECT * FROM FAILURE_REPORTS"):
            self._select(sql_norm, params)
        elif sql_norm.upper().startswith("UPDATE FAILURE_REPORTS"):
            self._update(sql_norm, params)
        elif sql_norm.upper().startswith("SELECT COALESCE(REASON_CODE"):
            self._count_by_reason(sql_norm, params)
        else:
            raise RuntimeError(f"unexpected sql: {sql_norm[:80]}")
        return self

    def _insert(self, params: tuple):
        # Columns order matches the INSERT in failure_reports.create
        (rid, sid, qid, question, answer, user_comment, sugg_page,
         reason_code, created, updated) = params
        self.tables["failure_reports"].rows.append({
            "id": rid, "session_id": sid, "query_id": qid,
            "question": question, "answer": answer,
            "user_comment": user_comment, "suggested_page": sugg_page,
            "reason_code": reason_code, "status": "open",
            "triage_notes": None,
            "created_at": created, "updated_at": updated,
        })

    def _select(self, sql_norm: str, params: tuple):
        rows = list(self.tables["failure_reports"].rows)
        if "STATUS = 'OPEN'" in sql_norm.upper():
            rows = [r for r in rows if r["status"] == "open"]
        if "CREATED_AT >=" in sql_norm.upper():
            # Params order: (since_iso, limit)
            since = params[0]
            rows = [r for r in rows if r["created_at"] >= since]
        rows.sort(key=lambda r: r["created_at"], reverse=True)
        limit = params[-1]
        self.last_result = rows[: int(limit)]

    def _update(self, sql_norm: str, params: tuple):
        # Last param is report_id, others map to SET clauses in order they appear.
        rid = params[-1]
        sets = {}
        for clause in sql_norm[sql_norm.upper().index("SET") + 3:sql_norm.upper().index("WHERE")].split(","):
            col = clause.strip().split()[0]
            sets[col] = None  # placeholder
        # We care only about status / triage_notes / updated_at in order.
        col_names = []
        for c in ("status", "triage_notes"):
            if f"{c.upper()} = %S" in sql_norm.upper():
                col_names.append(c)
        col_names.append("updated_at")
        values = params[: len(col_names)]

        for row in self.tables["failure_reports"].rows:
            if row["id"] != rid:
                continue
            for c, v in zip(col_names, values):
                row[c] = v
            self.last_result = [dict(row)]
            return
        self.last_result = []

    def _count_by_reason(self, sql_norm: str, params: tuple):
        rows = list(self.tables["failure_reports"].rows)
        if "CREATED_AT >=" in sql_norm.upper():
            since = params[0]
            rows = [r for r in rows if r["created_at"] >= since]
        counts: dict[str, int] = {}
        for r in rows:
            key = r.get("reason_code") or "unspecified"
            counts[key] = counts.get(key, 0) + 1
        self.last_result = [{"reason": k, "n": v} for k, v in counts.items()]

    def fetchone(self):
        return self.last_result[0] if self.last_result else None

    def fetchall(self):
        return list(self.last_result)


class _FakeCtx:
    def __init__(self, conn: _FakeConn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, *a):
        return False


@pytest.fixture
def fake_db(monkeypatch):
    tables = {"failure_reports": _FakeTable()}
    conn = _FakeConn(tables)
    stub = types.ModuleType("app.database")
    stub.get_db = lambda: _FakeCtx(conn)
    monkeypatch.setitem(sys.modules, "app.database", stub)

    # Force a fresh import of the service so its top-level
    # ``from app.database import get_db`` binds to the new stub. Both
    # sys.modules and the attribute on the parent package must go: plain
    # ``from app.services import failure_reports`` resolves via the parent's
    # attribute and would otherwise return the previous fixture's closure.
    import app.services as _app_services
    sys.modules.pop("app.services.failure_reports", None)
    if hasattr(_app_services, "failure_reports"):
        delattr(_app_services, "failure_reports")
    try:
        yield tables
    finally:
        sys.modules.pop("app.services.failure_reports", None)
        if hasattr(_app_services, "failure_reports"):
            delattr(_app_services, "failure_reports")


# ── Tests ───────────────────────────────────────────────────────────────────

def test_create_persists_row(fake_db):
    from app.services import failure_reports as svc

    row = svc.create(
        session_id="sess-1", question="Why 25%?",
        answer="At 200 A on 240 VAC, the MIG duty cycle is 25%.",
        user_comment="not what the manual says",
        suggested_page=7, reason_code="wrong_value",
    )
    assert row["status"] == "open"
    assert row["reason_code"] == "wrong_value"
    assert len(fake_db["failure_reports"].rows) == 1


def test_create_rejects_empty_question(fake_db):
    from app.services import failure_reports as svc
    with pytest.raises(ValueError):
        svc.create(session_id="s", question="   ", answer="a")


def test_create_rejects_empty_answer(fake_db):
    from app.services import failure_reports as svc
    with pytest.raises(ValueError):
        svc.create(session_id="s", question="q", answer="")


def test_create_rejects_unknown_reason(fake_db):
    from app.services import failure_reports as svc
    with pytest.raises(ValueError):
        svc.create(session_id="s", question="q", answer="a", reason_code="banana")


def test_list_open_returns_recent_first(fake_db):
    from app.services import failure_reports as svc

    svc.create(session_id="s", question="q1", answer="a1")
    svc.create(session_id="s", question="q2", answer="a2")
    rows = svc.list_open()
    assert len(rows) == 2
    # Most recent first
    assert rows[0]["question"] == "q2"


def test_list_open_honours_limit(fake_db):
    from app.services import failure_reports as svc

    for i in range(5):
        svc.create(session_id="s", question=f"q{i}", answer="a")
    rows = svc.list_open(limit=2)
    assert len(rows) == 2


def test_count_by_reason(fake_db):
    from app.services import failure_reports as svc

    svc.create(session_id="s", question="q", answer="a", reason_code="wrong_value")
    svc.create(session_id="s", question="q", answer="a", reason_code="wrong_value")
    svc.create(session_id="s", question="q", answer="a", reason_code="missing_citation")
    svc.create(session_id="s", question="q", answer="a")
    counts = svc.count_by_reason()
    assert counts.get("wrong_value") == 2
    assert counts.get("missing_citation") == 1
    assert counts.get("unspecified") == 1


def test_valid_reasons_enum_has_expected_values():
    from app.services import failure_reports as svc
    assert svc.VALID_REASONS == frozenset({
        "wrong_value", "missing_citation", "paraphrased_safety",
        "wrong_intent", "other",
    })
