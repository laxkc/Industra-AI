"""Per-session conversation history loader."""
from __future__ import annotations

from app.database import get_db


def load_history(session_id: str) -> list[dict[str, str]]:
    """Fetch the last 4 {question, answer} pairs for a session, oldest first."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT question, answer
            FROM session_queries
            WHERE session_id = %s AND status = 'answered'
            ORDER BY created_at DESC
            LIMIT 4
            """,
            (session_id,),
        ).fetchall()
    return [{"question": r["question"], "answer": r["answer"] or ""} for r in reversed(rows)]
