import asyncio as _asyncio
import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import StreamingResponse as _StreamingResponse
from pydantic import BaseModel

from app.database import get_db
from app.schemas.document import DocumentResponse
from app.schemas.session import SessionDocumentsResponse, SessionResponse

_qlog = logging.getLogger(__name__)

router = APIRouter(prefix="/sessions", tags=["sessions"])


def _build_display_name() -> str:
    now = datetime.now(timezone.utc)
    return f"Session · {now.strftime('%b %d, %H:%M')}"


def _row_to_session(row: dict, conn, include_documents: bool = False) -> SessionResponse:
    """Enrich a sessions row with live document counts (and optionally documents)."""
    sid = str(row["id"])

    counts = conn.execute(
        """
        SELECT
            COUNT(*)                                          AS total,
            COUNT(*) FILTER (WHERE status = 'embedded')      AS ready,
            COUNT(*) FILTER (WHERE status = 'failed')        AS failed
        FROM documents
        WHERE session_id = %s
        """,
        (sid,),
    ).fetchone()

    documents = []
    if include_documents:
        doc_rows = conn.execute(
            "SELECT * FROM documents WHERE session_id = %s ORDER BY created_at ASC",
            (sid,),
        ).fetchall()
        documents = [_row_to_document(r) for r in doc_rows]

    return SessionResponse(
        session_id=sid,
        display_name=row["display_name"],
        status=row["status"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_error=row.get("last_error"),
        document_count=counts["total"],
        ready_document_count=counts["ready"],
        failed_document_count=counts["failed"],
        documents=documents,
    )


def _row_to_document(row: dict) -> DocumentResponse:
    return DocumentResponse(
        document_id=str(row["id"]),
        session_id=str(row["session_id"]) if row["session_id"] else None,
        original_filename=row["original_filename"],
        mime_type=row["mime_type"],
        status=row["status"],
        latest_version_id=str(row["latest_version_id"]) if row["latest_version_id"] else None,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_error=row["last_error"],
    )


# ── POST /sessions ────────────────────────────────────────────────────────────

class CreateSessionBody(BaseModel):
    display_name: Optional[str] = None


@router.post("", response_model=SessionResponse, status_code=201)
def create_session(
    body: CreateSessionBody = Body(default_factory=CreateSessionBody),
) -> SessionResponse:
    name = (body.display_name or "").strip() or _build_display_name()
    with get_db() as conn:
        row = conn.execute(
            """
            INSERT INTO sessions (id, display_name, status)
            VALUES (gen_random_uuid(), %s, 'active')
            RETURNING *
            """,
            (name,),
        ).fetchone()
        return _row_to_session(row, conn)


# ── GET /sessions ────────────────────────────────────────────────────────────

@router.get("", response_model=list[SessionResponse])
def list_sessions(limit: int = 20) -> list[SessionResponse]:
    """Return all sessions ordered by most-recently-updated."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM sessions ORDER BY updated_at DESC LIMIT %s",
            (limit,),
        ).fetchall()
        return [_row_to_session(row, conn) for row in rows]


# ── GET /sessions/latest ─────────────────────────────────────────────────────

@router.get("/latest", response_model=SessionResponse | None)
def get_latest_session() -> SessionResponse | None:
    """Return the most-recently-updated session that has at least one document, or None."""
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT s.*
            FROM sessions s
            WHERE EXISTS (
                SELECT 1 FROM documents d WHERE d.session_id = s.id
            )
            ORDER BY s.updated_at DESC
            LIMIT 1
            """
        ).fetchone()
        if not row:
            return None
        return _row_to_session(row, conn)


# ── GET /sessions/{session_id} ────────────────────────────────────────────────

@router.get("/{session_id}", response_model=SessionResponse)
def get_session(session_id: str) -> SessionResponse:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM sessions WHERE id = %s",
            (session_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Session not found")
        return _row_to_session(row, conn, include_documents=True)


# ── DELETE /sessions/{session_id} ────────────────────────────────────────────

@router.delete("/{session_id}", status_code=204)
def delete_session(session_id: str) -> None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM sessions WHERE id = %s", (session_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Session not found")

        # Explicit cascade: jobs → documents → session_queries → session
        # session_memory cascades automatically via ``ON DELETE CASCADE``
        # on the FK (see app/models/schema.py Y-1); explicit DELETE here
        # is redundant but defensive when the DB lacks cascade support.
        conn.execute(
            "DELETE FROM jobs WHERE document_id IN (SELECT id FROM documents WHERE session_id = %s)",
            (session_id,),
        )
        conn.execute("DELETE FROM documents WHERE session_id = %s", (session_id,))
        conn.execute("DELETE FROM session_queries WHERE session_id = %s", (session_id,))
        conn.execute("DELETE FROM session_memory WHERE session_id = %s", (session_id,))
        conn.execute("DELETE FROM sessions WHERE id = %s", (session_id,))


# ── Phase Y-12: session memory privacy endpoints ─────────────────────────────
# GET returns the full snapshot for user-visible inspection (so a user
# can see what's stored about them).  DELETE lets them wipe it on demand
# without deleting the whole session.  Neither endpoint reads across
# sessions — Layer-1 session-scope isolation is the primary privacy
# guarantee.

@router.get("/{session_id}/memory")
def get_session_memory(session_id: str) -> dict:
    """Return the current memory snapshot for ``session_id``.

    Shape:
        {
          "session_id": str,
          "namespaces": {
            <ns>: { "content": {...}, "version": int, "updated_at": str? }
          }
        }

    Empty dict under ``namespaces`` when no memory has been written.
    Does NOT verify the session exists — memory is session-scoped
    and an empty result is the honest answer for an unknown id.
    """
    from app.agents import _memory  # noqa: PLC0415
    snap = _memory.view(session_id)
    return {
        "session_id": session_id,
        "namespaces": {
            name: {
                "content":    entry.content,
                "version":    entry.version,
                "updated_at": entry.updated_at_iso,
            }
            for name, entry in (snap.namespaces or {}).items()
        },
    }


@router.delete("/{session_id}/memory", status_code=200)
def clear_session_memory(session_id: str) -> dict:
    """Wipe all memory namespaces for a session without deleting the
    session itself.  Returns ``{"cleared": <n>}`` where n is the row
    count removed.  Idempotent — calling on an empty session returns
    ``{"cleared": 0}``."""
    from app.agents import _memory  # noqa: PLC0415
    n = _memory.clear(session_id)
    return {"session_id": session_id, "cleared": int(n)}


# ── GET /sessions/{session_id}/documents ─────────────────────────────────────

@router.get("/{session_id}/documents", response_model=SessionDocumentsResponse)
def list_session_documents(session_id: str) -> SessionDocumentsResponse:
    with get_db() as conn:
        session_row = conn.execute(
            "SELECT id FROM sessions WHERE id = %s",
            (session_id,),
        ).fetchone()
        if not session_row:
            raise HTTPException(status_code=404, detail="Session not found")

        rows = conn.execute(
            "SELECT * FROM documents WHERE session_id = %s ORDER BY created_at ASC",
            (session_id,),
        ).fetchall()

        return SessionDocumentsResponse(
            session_id=session_id,
            documents=[_row_to_document(r) for r in rows],
        )


# ── GET /sessions/{session_id}/starter-questions ─────────────────────────────

from app.schemas.starter import StarterQuestionsResponse  # noqa: E402
from app.services.starter_questions import generate_starter_questions  # noqa: E402


@router.get(
    "/{session_id}/starter-questions",
    response_model=StarterQuestionsResponse,
)
def list_starter_questions(session_id: str) -> StarterQuestionsResponse:
    """Four starter prompts tailored to the session's embedded docs.

    Forge v6 Ready-summary fuel — surfaced by the client's
    `useStarterQuestions(sessionId)` hook.  Returns 422 when the session
    has no embedded docs yet (client falls back to curated prompts).
    Tier-a heuristic only; LLM rewrite is S-3.
    """
    with get_db() as conn:
        session_row = conn.execute(
            "SELECT id FROM sessions WHERE id = %s",
            (session_id,),
        ).fetchone()
        if not session_row:
            raise HTTPException(status_code=404, detail="Session not found")

        embedded_count_row = conn.execute(
            """
            SELECT COUNT(*) AS n
            FROM documents
            WHERE session_id = %s AND status = 'embedded'
            """,
            (session_id,),
        ).fetchone()
    if not embedded_count_row or embedded_count_row["n"] == 0:
        raise HTTPException(
            status_code=422,
            detail="No embedded documents yet — retry once indexing completes.",
        )

    items = generate_starter_questions(session_id)
    return StarterQuestionsResponse(items=items)


# ── POST /sessions/{session_id}/documents (file upload) ──────────────────────

import uuid  # noqa: E402

from fastapi import UploadFile, File  # noqa: E402

from app.services.storage import create_document_dirs, save_uploaded_pdf  # noqa: E402


@router.post("/{session_id}/documents", response_model=DocumentResponse, status_code=201)
async def upload_session_document(
    session_id: str,
    file: UploadFile = File(...),
) -> DocumentResponse:
    with get_db() as conn:
        session_row = conn.execute(
            "SELECT id FROM sessions WHERE id = %s",
            (session_id,),
        ).fetchone()
        if not session_row:
            raise HTTPException(status_code=404, detail="Session not found")

    allowed = {"application/pdf", "text/plain", "text/markdown"}
    content_type = file.content_type or ""
    filename = file.filename or "upload"
    if content_type not in allowed and not filename.endswith((".pdf", ".txt", ".md")):
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type: {content_type}. Upload a PDF, TXT, or MD file.",
        )

    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    # Generate document_id in Python so we can save the file before INSERT
    document_id = str(uuid.uuid4())
    create_document_dirs(document_id)
    saved_path = save_uploaded_pdf(document_id, file_bytes)

    with get_db() as conn:
        row = conn.execute(
            """
            INSERT INTO documents (id, session_id, original_filename, mime_type, status, storage_path)
            VALUES (%s, %s, %s, %s, 'uploaded', %s)
            RETURNING *
            """,
            (document_id, session_id, filename, content_type or "application/pdf", str(saved_path)),
        ).fetchone()

        # Auto-rename session on first upload — strip extension, max 60 chars
        doc_count = conn.execute(
            "SELECT COUNT(*) AS n FROM documents WHERE session_id = %s",
            (session_id,),
        ).fetchone()["n"]
        if doc_count == 1:
            import os as _os
            base_name = _os.path.splitext(filename)[0][:60]
            conn.execute(
                "UPDATE sessions SET display_name = %s, updated_at = now() WHERE id = %s",
                (base_name, session_id),
            )

    return DocumentResponse(
        document_id=document_id,
        session_id=session_id,
        original_filename=row["original_filename"],
        mime_type=row["mime_type"],
        status=row["status"],
        latest_version_id=None,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_error=None,
    )


# ── GET /sessions/{session_id}/queries ───────────────────────────────────────

from app.schemas.query import (  # noqa: E402
    SessionQueryHistoryItem,
    SessionQueryHistoryResponse,
    SessionQueryRequest,
    SessionQueryResponse,
    QueryMatch,
)


@router.get("/{session_id}/queries", response_model=SessionQueryHistoryResponse)
def list_session_queries(session_id: str) -> SessionQueryHistoryResponse:
    """Return the query history for a session."""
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

    import json as _json  # noqa: PLC0415

    def _parse_json(val, default):
        if val is None:
            return default
        if isinstance(val, (list, dict)):
            return val
        try:
            return _json.loads(val)
        except Exception:
            return default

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
                # Phase Q — faithful trail for reload parity.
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

@router.post("/{session_id}/query_stream")
async def orchestrator_stream_query(
    session_id: str,
    body: SessionQueryRequest,
) -> _StreamingResponse:
    """
    Stream the orchestrator's FinalEvents (§2.2 + §8.1) to the browser as SSE.

    Event format::

        data: {"type": "plan", "payload": {...}}
        data: {"type": "tool_start", "payload": {...}}
        data: {"type": "verdict", "payload": {...}}
        data: {"type": "done", "payload": {...}}

    Clients consume this via the ``use-agent-stream`` hook.  The legacy
    ``/query/stream`` endpoint + its hook were deleted in Phase 7.
    """
    import json as _json_s  # noqa: PLC0415

    # ── Validate session + document ───────────────────────────────────────────
    with get_db() as conn:
        session_row = conn.execute(
            "SELECT id FROM sessions WHERE id = %s", (session_id,)
        ).fetchone()
        if not session_row:
            raise HTTPException(status_code=404, detail="Session not found")
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question must not be empty.")

    # Phase Y-8 — document_ids may be empty when the session has a
    # ``document_context.current_document_id`` from a prior turn; the
    # orchestrator backfills from memory.  If memory is also empty the
    # retrieval stage returns thin evidence and the verifier surfaces
    # the real error through the normal event stream.
    primary_doc_id = body.document_ids[0] if body.document_ids else None

    async def event_stream():
        # Run the orchestrator in a thread so the synchronous LLM / retrieval
        # calls don't block the event loop.  The orchestrator produces all
        # events at once today; Phase 6 will restructure it to yield
        # incrementally.
        try:
            from app.agents import orchestrator as _orch
            result = await _asyncio.to_thread(
                _orch.run_turn,
                question,
                document_id=primary_doc_id,
                session_id=session_id,
            )
        except Exception as exc:
            _qlog.exception("Orchestrator raised inside SSE stream: %s", exc)
            yield (
                f"data: {_json_s.dumps({'type': 'error', 'payload': {'message': str(exc)}})}\n\n"
            )
            yield f"data: {_json_s.dumps({'type': 'done', 'payload': {}})}\n\n"
            return

        # Emit each FinalEvent in order.
        for ev in result.events:
            yield f"data: {_json_s.dumps(ev.to_dict(), default=str)}\n\n"
            # Yield control briefly so the client can render between events.
            await _asyncio.sleep(0)

        # ── Persistence: stash the full snapshot on session_queries ──────────
        try:
            plan_json    = _json_s.dumps(result.plan.to_dict(), default=str)
            verdict_json = _json_s.dumps(
                result.verification.to_dict() if result.verification is not None else None,
                default=str,
            )
            repro = result.reproducibility or {}
            prompt_versions_json = _json_s.dumps(repro.get("prompts") or {}, default=str)
            data_versions_json   = _json_s.dumps(repro.get("data") or {}, default=str)
            answer_text = result.response.answer_text if result.response else ""
            confidence  = result.response.confidence_band if result.response else "low"
            pages_cited = sorted({c.page for c in (result.response.citations if result.response else [])})
            sections_cited = sorted({
                c.section for c in (result.response.citations if result.response else [])
                if c.section
            })
            # Phase 4 of docs/web-refactor-plan.md: persist the typed
            # artifact payload as-is (JSONB) instead of JSON-stringifying
            # it inside ``content``.  Frontend ArtifactRouter dispatches
            # on ``artifact_type`` and consumes the typed dict directly.
            # Phase T: run through the canonical normaliser so persisted
            # ``content`` matches the shape documented in docs/api.md
            # §6.6 — str for flowchart/diagram/text, dict for
            # calculator/configurator/card.  The pydantic ``Artifact``
            # response model can then validate every reload without 500s.
            artifact_payload = None
            if result.response and result.response.artifact_payload is not None:
                from app.schemas.artifact_normalise import normalise_artifact  # noqa: PLC0415
                canonical = normalise_artifact(
                    result.plan.output_type,
                    result.response.artifact_payload,
                )
                if canonical is not None:
                    artifact_payload = {
                        "artifact_type": result.plan.output_type.value,
                        "content":       canonical,
                        "title":         f"{result.plan.intent.value.title()} — {result.plan.output_type.value}",
                    }

            # Phase Q: faithful trail for reload parity. Pair each
            # `tool_start` with its matching `tool_end` so the hydrator
            # can render ThinkingTrail rows identical to the live state.
            from app.schemas.agent import EventType as _EventType  # noqa: PLC0415
            tool_calls_list: list[dict] = []
            _tool_ok: dict[str, bool] = {}
            for _ev in result.events:
                if _ev.type == _EventType.TOOL_END:
                    _tool_ok[str(_ev.payload.get("tool", ""))] = bool(
                        _ev.payload.get("ok", True)
                    )
            for _ev in result.events:
                if _ev.type == _EventType.TOOL_START:
                    _tool_name = str(_ev.payload.get("tool", ""))
                    tool_calls_list.append({
                        "tool":     _tool_name,
                        "parallel": bool(_ev.payload.get("parallel", False)),
                        "ok":       _tool_ok.get(_tool_name),
                    })
            tool_calls_json = _json_s.dumps(tool_calls_list)

            evidence_json = _json_s.dumps(
                result.evidence.to_dict() if result.evidence is not None else None,
                default=str,
            )

            skill_used = (
                result.response.skill_used if result.response and result.response.skill_used
                else result.plan.skill
            )

            import os as _os  # noqa: PLC0415
            event_log_value: str | None = None
            if _os.environ.get("PROX_PERSIST_EVENT_LOG") == "1":
                event_log_value = _json_s.dumps(
                    [e.to_dict() for e in result.events], default=str
                )

            with get_db() as conn:
                conn.execute(
                    """
                    INSERT INTO session_queries
                        (id, session_id, document_id, question, answer, status,
                         confidence, pages_cited, sections_cited, has_diagrams,
                         image_paths, context_truncated, artifact, matches,
                         plan_json, verdict_json, prompt_versions_json, data_versions_json,
                         agent_source,
                         tool_calls, evidence, skill_used, event_log)
                    VALUES
                        (gen_random_uuid(), %s, %s, %s, %s, 'answered',
                         %s, %s::jsonb, %s::jsonb, %s,
                         %s::jsonb, %s, %s::jsonb, %s::jsonb,
                         %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb,
                         %s,
                         %s::jsonb, %s::jsonb, %s, %s::jsonb)
                    """,
                    (
                        session_id, primary_doc_id, question, answer_text,
                        confidence,
                        _json_s.dumps(pages_cited),
                        _json_s.dumps(sections_cited),
                        False,                                  # has_diagrams handled by artifact path
                        _json_s.dumps([]),
                        bool(result.evidence.was_truncated),
                        _json_s.dumps(artifact_payload),
                        _json_s.dumps([]),
                        plan_json, verdict_json,
                        prompt_versions_json, data_versions_json,
                        # Phase R-3: error turns (responder fell back)
                        # annotate the row so dashboards can count them
                        # without a string-match against answer text.
                        "orchestrator_error" if result.response is None else "orchestrator",
                        tool_calls_json, evidence_json, skill_used, event_log_value,
                    ),
                )
        except Exception as exc:
            _qlog.error("Failed to persist orchestrator query: %s", exc)

    return _StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
