"""Per-turn query streaming — ``POST /sessions/{id}/query_stream``.

One endpoint. Loads history, runs the responder, streams SSE events,
persists the turn. See ``app/responder.py`` for the turn flow.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app import responder as _resp
from app.database import get_db
from app.schemas.query import SessionQueryRequest

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/sessions", tags=["sessions"])


@router.post("/{session_id}/query_stream")
async def stream_session_query(
    session_id: str,
    body: SessionQueryRequest,
) -> StreamingResponse:
    """Stream a single-turn RAG answer as SSE.

    Event sequence::

        data: {"type": "plan",     "payload": {...}}     # minimal metadata
        data: {"type": "evidence", "payload": {...}}     # retrieval summary
        data: {"type": "token" | "artifact", "payload": {...}}   # terminal
        data: {"type": "done",     "payload": {}}

    Errors emit an ``error`` event followed by ``done``.
    """
    with get_db() as conn:
        session_row = conn.execute(
            "SELECT id FROM sessions WHERE id = %s", (session_id,)
        ).fetchone()
        if not session_row:
            raise HTTPException(status_code=404, detail="Session not found")

    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question must not be empty.")

    primary_doc_id = body.document_ids[0] if body.document_ids else None

    async def event_stream():
        # Flush headers + first bytes immediately.
        yield ": ready\n\n"

        # Run retrieval + Claude in a worker thread. While it's running,
        # emit a heartbeat every few seconds so the TCP connection sees
        # continuous traffic and no middlebox (or the client) drops an
        # idle idle-looking stream.
        work = asyncio.create_task(
            asyncio.to_thread(
                _run_turn,
                question,
                session_id=session_id,
                document_id=primary_doc_id,
            )
        )
        while not work.done():
            try:
                await asyncio.wait_for(asyncio.shield(work), timeout=3.0)
            except asyncio.TimeoutError:
                yield ": heartbeat\n\n"
            except Exception:
                # The shielded task raised. `work.done()` is now True so
                # the loop exits; `await work` below re-raises with the
                # real traceback for the outer handler.
                break

        try:
            result = await work
        except Exception as exc:
            logger.exception("Responder raised inside SSE stream: %s", exc)
            yield f"data: {json.dumps({'type': 'error', 'payload': {'message': str(exc)}})}\n\n"
            yield f"data: {json.dumps({'type': 'done', 'payload': {}})}\n\n"
            return

        for ev in result.events:
            yield f"data: {json.dumps(ev, default=str)}\n\n"
            await asyncio.sleep(0)

        _persist_turn(session_id, primary_doc_id, question, result)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _run_turn(
    question: str,
    *,
    session_id: str,
    document_id: str | None,
):
    """Load history + run one turn. Packaged here so the router can
    run the whole blocking sequence in a single worker thread."""
    try:
        history = _resp.load_history(session_id)
    except Exception:
        history = []
    return _resp.answer_turn(
        question,
        session_id=session_id,
        document_id=document_id,
        history=history,
    )


def _persist_turn(session_id: str, document_id: str | None, question: str, result) -> None:
    """Best-effort persistence of a completed turn. Logs, never raises.

    ``status`` and ``agent_source`` are bound from the actual outcome
    (which fallback layer served the answer).  ``error_code`` is
    populated only when no response made it out — the templated
    fallback counts as an answer."""
    try:
        answer_text = result.response.answer_text if result.response else ""
        confidence = result.response.confidence_band if result.response else "low"
        citations = result.response.citations if result.response else []
        pages_cited = sorted({c.page for c in citations})
        sections_cited = sorted({c.section for c in citations if c.section})
        artifact_payload = result.response.artifact_payload if result.response else None

        # Outcome → DB column values.
        #   status: "answered" when any layer produced a response;
        #           "errored" only when even the templated fallback
        #           didn't fire.
        #   agent_source: which fallback layer served the answer.
        if result.response is None:
            status = "errored"
            agent_source = "responder_error"
        else:
            status = "answered"
            agent_source = {
                "primary":       "responder",
                "no_memory":     "responder_no_memory",
                "template":      "responder_template",
                "text_degraded": "responder_text_degraded",
            }.get(getattr(result, "layer_used", "primary"), "responder")
        # ``error_code`` is set on genuine failures OR when the
        # templated fallback fired (so dashboards can group on it).
        # No-memory-fallback successes leave this null.
        error_code: str | None = None
        if result.error:
            error_code = str(result.error)
        elif getattr(result, "layer_used", "primary") == "template":
            error_code = "served_via_template"

        event_log_value: str | None = None
        if os.environ.get("PROX_PERSIST_EVENT_LOG") == "1":
            event_log_value = json.dumps(result.events, default=str)

        cost_metrics_value = (
            json.dumps(result.cost_metrics) if result.cost_metrics else None
        )
        # Phase H — coverage telemetry: dataclass → flat dict.
        coverage_metrics_value = None
        if getattr(result, "coverage", None) is not None:
            cov = result.coverage
            coverage_metrics_value = json.dumps({
                "strength":                 getattr(cov, "strength", None),
                "top_score":                getattr(cov, "top_score", None),
                "score_spread":             getattr(cov, "score_spread", None),
                "lexical_signal":           getattr(cov, "lexical_signal", None),
                "has_required_chunk_types": getattr(cov, "has_required_chunk_types", None),
                "reason":                   getattr(cov, "reason", None),
                "confidence_cap":           getattr(cov, "confidence_cap", None),
            })
        # Phase I — grounding telemetry.
        grounding_metrics_value = None
        if getattr(result, "grounding", None) is not None:
            gr = result.grounding
            grounding_metrics_value = json.dumps({
                "grounded":                gr.grounded,
                "uncited_claim_count":     gr.uncited_claim_count,
                "invalid_citation_count":  gr.invalid_citation_count,
                "unanchored_number_count": gr.unanchored_number_count,
                "reason":                  gr.reason,
                "confidence_cap":          gr.confidence_cap,
            })
        # Phase J — confidence calibration breakdown.
        confidence_metrics_value = (
            json.dumps(result.confidence_metrics)
            if getattr(result, "confidence_metrics", None) else None
        )

        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO session_queries
                    (id, session_id, document_id, question, answer, status,
                     confidence, pages_cited, sections_cited, has_diagrams,
                     image_paths, context_truncated, artifact, matches,
                     skill_used, event_log, agent_source, intent, error_code,
                     cost_metrics, coverage_metrics, grounding_metrics,
                     confidence_metrics)
                VALUES
                    (gen_random_uuid(), %s, %s, %s, %s, %s,
                     %s, %s::jsonb, %s::jsonb, %s,
                     %s::jsonb, %s, %s::jsonb, %s::jsonb,
                     %s, %s::jsonb, %s, %s, %s,
                     %s::jsonb, %s::jsonb, %s::jsonb,
                     %s::jsonb)
                """,
                (
                    session_id, document_id, question, answer_text, status,
                    confidence,
                    json.dumps(pages_cited),
                    json.dumps(sections_cited),
                    False,
                    json.dumps([]),
                    bool(result.was_truncated),
                    json.dumps(artifact_payload),
                    json.dumps([]),
                    result.skill_used,
                    event_log_value,
                    agent_source,
                    result.intent,
                    error_code,
                    cost_metrics_value,
                    coverage_metrics_value,
                    grounding_metrics_value,
                    confidence_metrics_value,
                ),
            )
    except Exception as exc:
        logger.error("Failed to persist query: %s", exc)
