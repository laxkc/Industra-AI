"""Session query history — ``GET /sessions/{id}/queries``.

Returns every turn ever answered in the session, oldest first, with
the full rich-context row (artifact, citations, thinking-trail
columns when present).
"""

from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException

from app.database import get_db
from app.schemas.query import SessionQueryHistoryItem, SessionQueryHistoryResponse

router = APIRouter(prefix="/sessions", tags=["sessions"])


def _parse_json(val, default):
    if val is None:
        return default
    if isinstance(val, (list, dict)):
        return val
    try:
        return json.loads(val)
    except Exception:
        return default


@router.get("/{session_id}/queries", response_model=SessionQueryHistoryResponse)
def list_session_queries(session_id: str) -> SessionQueryHistoryResponse:
    """Return every turn for this session, oldest first."""
    with get_db() as conn:
        session_row = conn.execute(
            "SELECT id FROM sessions WHERE id = %s", (session_id,)
        ).fetchone()
        if not session_row:
            raise HTTPException(status_code=404, detail="Session not found")

        rows = conn.execute(
            """
            SELECT id, session_id, document_id, question, answer, status, created_at,
                   confidence, pages_cited, sections_cited, has_diagrams,
                   image_paths, context_truncated, artifact, matches,
                   plan_json, verdict_json,
                   tool_calls, evidence, skill_used, event_log
            FROM session_queries
            WHERE session_id = %s
            ORDER BY created_at ASC
            """,
            (session_id,),
        ).fetchall()

    return SessionQueryHistoryResponse(
        session_id=session_id,
        queries=[
            SessionQueryHistoryItem(
                query_id=str(r["id"]),
                session_id=str(r["session_id"]),
                document_id=str(r["document_id"]) if r["document_id"] else None,
                question=r["question"],
                answer=r["answer"] or "",
                status=r["status"],
                created_at=str(r["created_at"]),
                confidence=r["confidence"] or "low",
                pages_cited=_parse_json(r["pages_cited"], []),
                sections_cited=_parse_json(r["sections_cited"], []),
                has_diagrams=bool(r["has_diagrams"]),
                image_paths=_parse_json(r["image_paths"], []),
                context_truncated=bool(r["context_truncated"]),
                artifact=_parse_json(r["artifact"], None),
                matches=_parse_json(r["matches"], []),
                plan=_parse_json(r.get("plan_json"), None),
                verdict=_parse_json(r.get("verdict_json"), None),
                tool_calls=_parse_json(r.get("tool_calls"), None),
                evidence=_parse_json(r.get("evidence"), None),
                skill_used=r.get("skill_used"),
                event_log=_parse_json(r.get("event_log"), None),
            )
            for r in rows
        ],
    )
