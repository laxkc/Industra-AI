from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel

from app.database import get_db
from app.schemas.document import DocumentResponse
from app.schemas.session import SessionDocumentsResponse, SessionResponse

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
        conn.execute(
            "DELETE FROM jobs WHERE document_id IN (SELECT id FROM documents WHERE session_id = %s)",
            (session_id,),
        )
        conn.execute("DELETE FROM documents WHERE session_id = %s", (session_id,))
        conn.execute("DELETE FROM session_queries WHERE session_id = %s", (session_id,))
        conn.execute("DELETE FROM sessions WHERE id = %s", (session_id,))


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
                   image_paths, context_truncated, artifact, matches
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
            )
            for r in rows
        ],
    )


# ── POST /sessions/{session_id}/query ────────────────────────────────────────

import logging  # noqa: E402

from app.services.retrieval.hybrid import retrieve  # noqa: E402
from app.services.context_builder import build_context  # noqa: E402
from app.services.answerer import answer_question  # noqa: E402
from app.services.output_classifier import classify_output_type  # noqa: E402
from app.services.artifact_generator import generate_artifact  # noqa: E402
from app.schemas.query import Artifact as ArtifactSchema  # noqa: E402

_qlog = logging.getLogger(__name__)


@router.post("/{session_id}/query", response_model=SessionQueryResponse)
def query_session(session_id: str, body: SessionQueryRequest) -> SessionQueryResponse:
    """
    Phase 9 + 10 — Full RAG pipeline:
      1. retrieve       — hybrid RRF (semantic + lexical) across all requested documents
      2. build_context  — filter, dedup, sort, budget (Phase 8)
      3. answer_question — Claude claude-haiku-4-5 with tool_use (Phase 9)
      4. classify       — determine best output type (Phase 10)
      5. generate_artifact — produce diagram/flowchart/calculator/card/configurator (Phase 10)
      6. persist        — save to session_queries
      7. return         — SessionQueryResponse with answer + artifact + matches
    """
    # ── Validate session ──────────────────────────────────────────────────────
    with get_db() as conn:
        session_row = conn.execute(
            "SELECT id FROM sessions WHERE id = %s", (session_id,)
        ).fetchone()
        if not session_row:
            raise HTTPException(status_code=404, detail="Session not found")

    if not body.document_ids:
        raise HTTPException(status_code=400, detail="At least one document_id is required.")

    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question must not be empty.")

    top_k = max(5, min(body.limit * 3, 30))   # retrieve 3× requested matches; capped at 30

    # ── 1. Retrieve across all documents ─────────────────────────────────────
    all_results = []
    doc_meta: dict[str, dict] = {}   # document_id → {original_filename}

    with get_db() as conn:
        for doc_id in body.document_ids:
            doc_row = conn.execute(
                "SELECT id, original_filename FROM documents WHERE id = %s",
                (doc_id,),
            ).fetchone()
            if doc_row:
                doc_meta[doc_id] = {"original_filename": doc_row["original_filename"]}

    for doc_id in body.document_ids:
        try:
            hits = retrieve(
                query=question,
                document_id=doc_id,
                top_k=top_k,
                mode="hybrid",
            )
            all_results.extend(hits)
        except RuntimeError as exc:
            _qlog.warning("retrieve() skipped document %s: %s", doc_id, exc)

    # Re-sort merged multi-doc results by RRF score descending
    all_results.sort(key=lambda r: r.rrf_score, reverse=True)
    all_results = all_results[:top_k]

    # ── 2. Build context ──────────────────────────────────────────────────────
    context = build_context(all_results)

    # ── 3. Ask Claude ─────────────────────────────────────────────────────────
    answer_obj = answer_question(question, context)

    # ── 4. Classify output type + generate artifact (Phase 10) ───────────────
    output_type = classify_output_type(question, answer_obj.answer)
    _qlog.info("Output classifier → %s for question: %r", output_type, question[:60])

    artifact_obj: ArtifactSchema | None = None
    if output_type != "text":
        try:
            raw_artifact = generate_artifact(output_type, question, context, answer_obj.answer)
            if raw_artifact.content.strip():
                artifact_obj = ArtifactSchema(
                    artifact_type=raw_artifact.artifact_type,
                    content=raw_artifact.content,
                    title=raw_artifact.title,
                )
        except Exception as exc:
            _qlog.error("Artifact generation failed (non-blocking): %s", exc)

    # ── 4a. Phase 3 agent orchestrator (opt-in via AGENT_ORCHESTRATOR_ENABLED) ─
    # Runs in shadow mode by default: the orchestrator's Plan + Response are
    # logged alongside the legacy answer but the user-visible payload is
    # unchanged.  Flip AGENT_ORCHESTRATOR_MODE=enforce to let high-confidence
    # orchestrator answers replace the legacy one.  See docs/agent-refactor-plan.md
    # §§2.2, 12 Phase 3 and app/agents/shim.py for the override rules.
    try:
        from app.agents.shim import maybe_override
        _primary_doc_id = body.document_ids[0] if body.document_ids else ""
        _legacy_artifact_dict = artifact_obj.model_dump() if artifact_obj else None
        _shim_result = maybe_override(
            question=question,
            document_id=_primary_doc_id,
            legacy_answer_obj=answer_obj,
            legacy_artifact=_legacy_artifact_dict,
        )
        if _shim_result.source == "orchestrator":
            # Override only when the shim's own rules allow (enforce mode + high
            # confidence + non-fallback response).
            answer_obj.answer = _shim_result.answer_text
            answer_obj.pages_cited = _shim_result.pages_cited
            answer_obj.sections_cited = _shim_result.sections_cited
            answer_obj.confidence = _shim_result.confidence
            if _shim_result.artifact:
                artifact_obj = ArtifactSchema(
                    artifact_type=_shim_result.artifact.get("artifact_type", "text"),
                    content=_shim_result.artifact.get("content", ""),
                    title=_shim_result.artifact.get("title", ""),
                )
        if _shim_result.orchestrator_plan:
            _qlog.info(
                "Agent orchestrator ran (source=%s, plan.intent=%s, plan.confidence=%.2f)",
                _shim_result.source,
                _shim_result.orchestrator_plan.get("intent"),
                float(_shim_result.orchestrator_plan.get("confidence", 0.0)),
            )
    except Exception as exc:  # pragma: no cover — defensive
        _qlog.error("Agent shim failed (non-blocking): %s", exc)

    # Filter image_paths based on artifact type:
    #   calculator / configurator → visuals are the artifact, suppress raw images
    #   diagram artifact exists   → prefer artifact, suppress raw images
    #   has_diagrams + no artifact → return up to 3 most relevant images
    final_image_paths: list[str] = []
    if output_type in ("calculator", "configurator"):
        final_image_paths = []
    elif output_type == "diagram" and artifact_obj and artifact_obj.content:
        final_image_paths = []
    elif answer_obj.has_diagrams:
        final_image_paths = answer_obj.image_paths[:3]
    else:
        final_image_paths = answer_obj.image_paths

    # ── 5. Build QueryMatch list (top `limit` results) ────────────────────────
    primary_doc_id = body.document_ids[0] if body.document_ids else None

    matches: list[QueryMatch] = []
    for r in all_results[: body.limit]:
        chunk_doc_id = primary_doc_id or ""
        source_file = "unknown"
        for doc_id in body.document_ids:
            if doc_id in doc_meta:
                chunk_doc_id = doc_id
                source_file = doc_meta[doc_id]["original_filename"]
                break

        matches.append(
            QueryMatch(
                chunk_id=r.chunk_id,
                document_id=chunk_doc_id,
                source_file=source_file,
                score=r.rrf_score,
                text=r.text,
                chunk_type=r.chunk_type,
                page_number=r.page_number,
                section_heading=r.section_heading,
                image_path=r.image_path,
                asset_id=None,
            )
        )

    # ── 6. Persist full context to session_queries ────────────────────────────
    import json as _json  # noqa: PLC0415

    artifact_json = artifact_obj.model_dump() if artifact_obj else None
    matches_json = [m.model_dump() for m in matches]

    try:
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO session_queries
                    (id, session_id, document_id, question, answer, status,
                     confidence, pages_cited, sections_cited, has_diagrams,
                     image_paths, context_truncated, artifact, matches)
                VALUES
                    (gen_random_uuid(), %s, %s, %s, %s, 'answered',
                     %s, %s::jsonb, %s::jsonb, %s,
                     %s::jsonb, %s, %s::jsonb, %s::jsonb)
                """,
                (
                    session_id, primary_doc_id, question, answer_obj.answer,
                    answer_obj.confidence,
                    _json.dumps(answer_obj.pages_cited),
                    _json.dumps(answer_obj.sections_cited),
                    answer_obj.has_diagrams,
                    _json.dumps(final_image_paths),
                    context.was_truncated,
                    _json.dumps(artifact_json),
                    _json.dumps(matches_json),
                ),
            )
    except Exception as exc:
        _qlog.error("Failed to persist query to session_queries: %s", exc)

    return SessionQueryResponse(
        session_id=session_id,
        question=question,
        answer=answer_obj.answer,
        queried_document_ids=body.document_ids,
        matches=matches,
        pages_cited=answer_obj.pages_cited,
        sections_cited=answer_obj.sections_cited,
        has_diagrams=answer_obj.has_diagrams,
        confidence=answer_obj.confidence,
        image_paths=final_image_paths,
        context_truncated=context.was_truncated,
        artifact=artifact_obj,
    )


# ── POST /sessions/{session_id}/query/stream  (SSE) ──────────────────────────

import asyncio as _asyncio  # noqa: E402
import anthropic as _anthropic  # noqa: E402

from fastapi.responses import StreamingResponse as _StreamingResponse  # noqa: E402
from app.config import ANTHROPIC_API_KEY as _ANTHROPIC_API_KEY  # noqa: E402


_STREAM_SYSTEM_PROMPT = """\
You are a precise technical assistant for an equipment manual.

Answer the user's question using the provided context extracted from the manual.

Rules:
1. Use ALL relevant information present in the context — include exact values, steps, \
warnings, part numbers, and figure references.
2. If the context contains partial information, give the best answer you can and note \
what is covered.
3. Only say the manual lacks information if the context contains NOTHING relevant to the \
question at all — not when it has partial or related content.
4. Never invent values or steps not present in the context.
5. Use markdown formatting (bold, lists, tables) to make technical answers easy to scan.
"""


@router.post("/{session_id}/query/stream")
async def stream_query_session(
    session_id: str,
    body: SessionQueryRequest,
) -> _StreamingResponse:
    """
    Streaming RAG query via Server-Sent Events.
    Events emitted:
      {"event": "thinking"}
      {"event": "chunk",    "text": "..."}   — answer token by token
      {"event": "metadata", "confidence": "...", "pages_cited": [...], ...}
      {"event": "artifact", "artifact_type": "...", "content": "...", "title": "..."}
      {"event": "done"}
    """
    import json as _json_s  # noqa: PLC0415

    # ── Validate ──────────────────────────────────────────────────────────────
    with get_db() as conn:
        if not conn.execute("SELECT id FROM sessions WHERE id = %s", (session_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Session not found")

    if not body.document_ids:
        raise HTTPException(status_code=400, detail="At least one document_id is required.")

    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question must not be empty.")

    # ── Retrieve + build context (sync, before streaming starts) ─────────────
    top_k = max(5, min(body.limit * 3, 30))
    all_results = []
    doc_meta: dict[str, dict] = {}

    with get_db() as conn:
        for doc_id in body.document_ids:
            row = conn.execute(
                "SELECT id, original_filename FROM documents WHERE id = %s", (doc_id,)
            ).fetchone()
            if row:
                doc_meta[doc_id] = {"original_filename": row["original_filename"]}

    for doc_id in body.document_ids:
        try:
            hits = retrieve(query=question, document_id=doc_id, top_k=top_k, mode="hybrid")
            all_results.extend(hits)
        except RuntimeError as exc:
            _qlog.warning("stream_query: retrieve() skipped %s: %s", doc_id, exc)

    all_results.sort(key=lambda r: r.rrf_score, reverse=True)
    all_results = all_results[:top_k]
    context = build_context(all_results)

    primary_doc_id = body.document_ids[0] if body.document_ids else None

    # Build matches list
    stream_matches: list[QueryMatch] = []
    for r in all_results[: body.limit]:
        cdid = primary_doc_id or ""
        sf = "unknown"
        for did in body.document_ids:
            if did in doc_meta:
                cdid, sf = did, doc_meta[did]["original_filename"]
                break
        stream_matches.append(QueryMatch(
            chunk_id=r.chunk_id, document_id=cdid, source_file=sf,
            score=r.rrf_score, text=r.text, chunk_type=r.chunk_type,
            page_number=r.page_number, section_heading=r.section_heading,
            image_path=r.image_path, asset_id=None,
        ))

    user_message = (
        f"CONTEXT FROM THE MANUAL:\n{'─'*60}\n{context.text}\n{'─'*60}\n\nQUESTION: {question}"
    )

    async def event_stream():
        # ── Thinking indicator ────────────────────────────────────────────────
        yield f"data: {_json_s.dumps({'event': 'thinking'})}\n\n"
        await _asyncio.sleep(0)

        # ── Stream answer token by token ──────────────────────────────────────
        answer_text = ""
        client = _anthropic.Anthropic(api_key=_ANTHROPIC_API_KEY)

        try:
            with client.messages.stream(
                model="claude-haiku-4-5",
                max_tokens=1024,
                system=_STREAM_SYSTEM_PROMPT,
                messages=[{"role": "user", "content": user_message}],
            ) as stream:
                for text in stream.text_stream:
                    answer_text += text
                    yield f"data: {_json_s.dumps({'event': 'chunk', 'text': text})}\n\n"
                    await _asyncio.sleep(0)
        except Exception as exc:
            _qlog.error("Streaming Claude error: %s", exc)
            fallback = "The manual does not contain sufficient information to answer this question."
            yield f"data: {_json_s.dumps({'event': 'chunk', 'text': fallback})}\n\n"
            answer_text = fallback

        # ── Confidence heuristic ──────────────────────────────────────────────
        if not answer_text or "does not contain sufficient" in answer_text:
            confidence = "low"
        elif len(all_results) >= top_k // 2:
            confidence = "high"
        else:
            confidence = "medium"

        final_image_paths: list[str] = context.image_paths[:3] if context.image_paths else []

        # ── Metadata event ────────────────────────────────────────────────────
        meta = {
            "event": "metadata",
            "confidence": confidence,
            "pages_cited": context.pages_referenced,
            "sections_cited": context.section_headings,
            "has_diagrams": bool(context.image_paths),
            "image_paths": final_image_paths,
            "context_truncated": context.was_truncated,
            "matches": [m.model_dump() for m in stream_matches],
        }
        yield f"data: {_json_s.dumps(meta)}\n\n"
        await _asyncio.sleep(0)

        # ── Artifact (classify + generate) ────────────────────────────────────
        artifact_obj = None
        try:
            output_type = classify_output_type(question, answer_text)
            if output_type != "text":
                raw = generate_artifact(output_type, question, context, answer_text)
                if raw.content.strip():
                    artifact_obj = ArtifactSchema(
                        artifact_type=raw.artifact_type,
                        content=raw.content,
                        title=raw.title,
                    )
                    yield f"data: {_json_s.dumps({'event': 'artifact', **artifact_obj.model_dump()})}\n\n"
                    await _asyncio.sleep(0)
        except Exception as exc:
            _qlog.error("Streaming artifact error (non-blocking): %s", exc)

        # ── Persist ───────────────────────────────────────────────────────────
        try:
            with get_db() as conn:
                conn.execute(
                    """
                    INSERT INTO session_queries
                        (id, session_id, document_id, question, answer, status,
                         confidence, pages_cited, sections_cited, has_diagrams,
                         image_paths, context_truncated, artifact, matches)
                    VALUES
                        (gen_random_uuid(), %s, %s, %s, %s, 'answered',
                         %s, %s::jsonb, %s::jsonb, %s,
                         %s::jsonb, %s, %s::jsonb, %s::jsonb)
                    """,
                    (
                        session_id, primary_doc_id, question, answer_text,
                        confidence,
                        _json_s.dumps(context.pages_referenced),
                        _json_s.dumps(context.section_headings),
                        bool(context.image_paths),
                        _json_s.dumps(final_image_paths),
                        context.was_truncated,
                        _json_s.dumps(artifact_obj.model_dump() if artifact_obj else None),
                        _json_s.dumps([m.model_dump() for m in stream_matches]),
                    ),
                )
        except Exception as exc:
            _qlog.error("Failed to persist streaming query: %s", exc)

        yield f"data: {_json_s.dumps({'event': 'done'})}\n\n"

    return _StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── POST /sessions/{id}/query_stream — Phase 5 orchestrator SSE ─────────────
#
# New streaming endpoint that runs the Phase-3/4 agent orchestrator end to
# end and emits every FinalEvent as an SSE message.  The browser can render
# the thinking trail, redo/block/clarification events, and the final
# response without waiting for the whole turn to finish.
#
# Persistence (§10.6 of the refactor plan): on DONE the full plan /
# verdict / prompt_versions / data_versions snapshots are written to
# session_queries for reproducibility.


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

    Clients consume this via the ``use-query-stream-v2`` hook; the legacy
    hook continues to consume the original ``/query/stream`` endpoint.
    """
    import json as _json_s  # noqa: PLC0415

    # ── Validate session + document ───────────────────────────────────────────
    with get_db() as conn:
        session_row = conn.execute(
            "SELECT id FROM sessions WHERE id = %s", (session_id,)
        ).fetchone()
        if not session_row:
            raise HTTPException(status_code=404, detail="Session not found")
    if not body.document_ids:
        raise HTTPException(status_code=400, detail="At least one document_id is required.")
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question must not be empty.")

    primary_doc_id = body.document_ids[0]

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
            artifact_payload = None
            if result.response and result.response.artifact_payload is not None:
                artifact_payload = {
                    "artifact_type": result.plan.output_type.value,
                    "content":       result.response.artifact_payload,
                    "title":         f"{result.plan.intent.value.title()} — {result.plan.output_type.value}",
                }

            with get_db() as conn:
                conn.execute(
                    """
                    INSERT INTO session_queries
                        (id, session_id, document_id, question, answer, status,
                         confidence, pages_cited, sections_cited, has_diagrams,
                         image_paths, context_truncated, artifact, matches,
                         plan_json, verdict_json, prompt_versions_json, data_versions_json,
                         agent_source)
                    VALUES
                        (gen_random_uuid(), %s, %s, %s, %s, 'answered',
                         %s, %s::jsonb, %s::jsonb, %s,
                         %s::jsonb, %s, %s::jsonb, %s::jsonb,
                         %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb,
                         %s)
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
                        "orchestrator",
                    ),
                )
        except Exception as exc:
            _qlog.error("Failed to persist orchestrator query: %s", exc)

    return _StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
