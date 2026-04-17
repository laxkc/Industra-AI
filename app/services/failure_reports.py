"""
Service layer for the failure-report flow (§10.5 of the refactor plan).

Persists 👎 feedback + free-form comments into the ``failure_reports``
table.  Read-side helpers support the weekly triage pass (§10.3):

    python -m eval.triage --since=1-week-ago    # future Phase 5 tool

Storage contract
----------------

  failure_reports (
    id             UUID PRIMARY KEY,
    session_id     UUID NOT NULL,
    query_id       UUID NULL,
    question       TEXT NOT NULL,
    answer         TEXT NOT NULL,
    user_comment   TEXT NULL,
    suggested_page INTEGER NULL,
    reason_code    TEXT NULL,
    status         TEXT NOT NULL DEFAULT 'open',
    triage_notes   TEXT NULL,
    created_at     TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at     TIMESTAMP NOT NULL DEFAULT NOW()
  );

Functions raise :class:`ValueError` on caller mistakes (invalid UUIDs,
empty question) and let the DB driver raise on infrastructure errors.
The router catches both and maps to HTTP 4xx/5xx.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from app.database import get_db

logger = logging.getLogger(__name__)

VALID_STATUS = frozenset({"open", "triaged", "fixed"})
VALID_REASONS = frozenset({
    "wrong_value", "missing_citation", "paraphrased_safety",
    "wrong_intent", "other",
})


def _row_to_dict(row: dict) -> dict[str, Any]:
    """DB row → JSON-friendly dict matching :class:`FailureReportResponse`."""
    if row is None:
        return {}
    return {
        "id":             str(row["id"]),
        "session_id":     str(row["session_id"]),
        "query_id":       str(row["query_id"]) if row.get("query_id") else None,
        "question":       row["question"],
        "answer":         row["answer"],
        "user_comment":   row.get("user_comment"),
        "suggested_page": row.get("suggested_page"),
        "reason_code":    row.get("reason_code"),
        "status":         row.get("status", "open"),
        "triage_notes":   row.get("triage_notes"),
        "created_at":     row["created_at"],
        "updated_at":     row.get("updated_at"),
    }


def create(
    *,
    session_id: str,
    question: str,
    answer: str,
    query_id: str | None = None,
    user_comment: str | None = None,
    suggested_page: int | None = None,
    reason_code: str | None = None,
) -> dict[str, Any]:
    """Persist a new failure report. Returns the stored row as a dict."""
    q = (question or "").strip()
    a = (answer or "").strip()
    if not q:
        raise ValueError("failure_report.question must be non-empty")
    if not a:
        raise ValueError("failure_report.answer must be non-empty")
    if reason_code and reason_code not in VALID_REASONS:
        raise ValueError(f"reason_code {reason_code!r} not in {sorted(VALID_REASONS)}")

    row_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO failure_reports
                (id, session_id, query_id, question, answer,
                 user_comment, suggested_page, reason_code,
                 status, created_at, updated_at)
            VALUES
                (%s, %s, %s, %s, %s, %s, %s, %s, 'open', %s, %s)
            """,
            (row_id, session_id, query_id, q, a,
             user_comment, suggested_page, reason_code, now, now),
        )

    return {
        "id":             row_id,
        "session_id":     str(session_id),
        "query_id":       str(query_id) if query_id else None,
        "question":       q,
        "answer":         a,
        "user_comment":   user_comment,
        "suggested_page": suggested_page,
        "reason_code":    reason_code,
        "status":         "open",
        "triage_notes":   None,
        "created_at":     now,
        "updated_at":     now,
    }


def list_open(limit: int = 50) -> list[dict[str, Any]]:
    """Return the most recent ``status='open'`` reports."""
    limit = max(1, min(int(limit), 500))
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM failure_reports
            WHERE status = 'open'
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (limit,),
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def list_since(iso_date: str, limit: int = 500) -> list[dict[str, Any]]:
    """Return reports created on/after the ISO-formatted date (used by the weekly triage CLI)."""
    limit = max(1, min(int(limit), 5000))
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM failure_reports
            WHERE created_at >= %s
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (iso_date, limit),
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def update_status(report_id: str, *, status: str | None = None,
                   triage_notes: str | None = None) -> dict[str, Any] | None:
    """Patch a report's status and/or triage_notes. Returns updated row or None."""
    if status is not None and status not in VALID_STATUS:
        raise ValueError(f"status {status!r} not in {sorted(VALID_STATUS)}")

    set_parts: list[str] = []
    params: list[Any] = []
    if status is not None:
        set_parts.append("status = %s")
        params.append(status)
    if triage_notes is not None:
        set_parts.append("triage_notes = %s")
        params.append(triage_notes)
    if not set_parts:
        return None  # nothing to update
    set_parts.append("updated_at = %s")
    params.append(datetime.now(timezone.utc))
    params.append(report_id)

    with get_db() as conn:
        row = conn.execute(
            f"UPDATE failure_reports SET {', '.join(set_parts)} "
            f"WHERE id = %s RETURNING *",
            tuple(params),
        ).fetchone()
    return _row_to_dict(row) if row else None


def count_by_reason(since_iso: str | None = None) -> dict[str, int]:
    """Return ``{reason_code: count}`` optionally restricted to a time window.

    Used by the weekly dashboard to surface root-cause distribution.
    """
    clause = "WHERE created_at >= %s" if since_iso else ""
    args: tuple = (since_iso,) if since_iso else ()
    with get_db() as conn:
        rows = conn.execute(
            f"""
            SELECT COALESCE(reason_code, 'unspecified') AS reason, COUNT(*) AS n
            FROM failure_reports
            {clause}
            GROUP BY reason_code
            """,
            args,
        ).fetchall()
    return {r["reason"]: int(r["n"]) for r in rows}
