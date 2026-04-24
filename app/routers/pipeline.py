"""
Pipeline orchestrator — streams all 5 processing phases as SSE.

GET /api/sessions/{session_id}/documents/{document_id}/process-stream

Event schema (sent to client):
  event: phase_start      data: {"phase":"process","phase_index":0,"total_phases":5}
  event: phase_progress   data: {"phase":"process","status":"running","progress":40}
  event: phase_done       data: {"phase":"process","document_id":"...","status":"ready"}
  event: pipeline_done    data: {"document_id":"...","final_status":"embedded"}
  event: pipeline_error   data: {"phase":"process","error":"..."}
"""

import asyncio
import json
import logging
import time
from typing import AsyncGenerator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from app.background import (
    run_chunking_job,
    run_embedding_job,
    run_ingestion_job,
    run_reconstruction_job,
    run_structuring_job,
)
from app.database import get_db
from app.storage import list_page_jsons

logger = logging.getLogger("app.pipeline")
router = APIRouter()

PHASES: list[str] = ["process", "structure", "reconstruct", "chunk", "embed"]

_JOB_TYPES = {
    "process":     "ingestion",
    "structure":   "structuring",
    "reconstruct": "reconstruction",
    "chunk":       "chunking",
    "embed":       "embedding",
}
_QUEUED_MESSAGES = {
    "process":     "Queued for processing",
    "structure":   "Queued for structuring",
    "reconstruct": "Queued for reconstruction",
    "chunk":       "Queued for chunking",
    "embed":       "Queued for embedding",
}
_INTERIM_STATUS = {
    "process":     "parsing",
    "structure":   "structuring",
    "reconstruct": "reconstructing",
    "chunk":       "chunking",
    "embed":       "embedding",
}
_DONE_STATUS = {
    "process":     "ready",
    "structure":   "structured",
    "reconstruct": "reconstructed",
    "chunk":       "chunked",
    "embed":       "embedded",
}

# Timeout constants
_BASE_TIMEOUT = 120            # seconds — floor applied to every phase
_STRUCTURE_SECS_PER_PAGE = 15  # budget per page for the structure phase.
                                #
                                # Empirical observation: under API rate pressure each
                                # call can take 15–25 s (3 s call + up to 14 s backoff).
                                # With 5 workers the wall time per page is ~3–5 s on
                                # average, but we need headroom for burst retries.
                                #
                                # Budget math at 15 s/page:
                                #   48-page doc  → max(120, 48×15)  = 720 s
                                #   200-page doc → max(120, 200×15) = 3000 s
                                # Ideal wall time (5 workers, 3 s/call):
                                #   48-page doc  → 48/5 × 3 s ≈  30 s  (24× headroom)
                                #   200-page doc → 200/5 × 3 s ≈ 120 s (25× headroom)
                                # Worst-case wall time (all calls hit max retry ~25 s):
                                #   48-page doc  → 48/5 × 25 s = 240 s  (3× headroom)
                                #   200-page doc → 200/5 × 25 s = 1000 s (3× headroom)

_STATUS_TO_PHASE_INDEX = {
    "uploaded": 0,
    "parsing": 0,
    "ready": 1,
    "structuring": 1,
    "structured": 2,
    "reconstructing": 2,
    "reconstructed": 3,
    "chunking": 3,
    "chunked": 4,
    "embedding": 4,
    "embedded": 5,
}


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _phase_start_index_for_status(status: str) -> int:
    return _STATUS_TO_PHASE_INDEX.get(status, 0)


def _phase_timeout(phase: str, document_id: str) -> int:
    """
    Return a phase-specific timeout in seconds.

    The structure phase is the only one whose duration scales with page count —
    it makes one Claude API call per page. All other phases use the base timeout.

    For structure: timeout = max(base, page_count × per_page_budget)
    Example: 200-page doc → max(120, 200×5) = 1000 s
             20-page doc  → max(120, 20×5)  = 120 s  (floor kicks in)
    """
    if phase != "structure":
        return _BASE_TIMEOUT

    try:
        pages = list_page_jsons(document_id)
        n = len(pages) if pages else 50  # safe fallback if parsed pages are missing
    except Exception:
        n = 50

    timeout = max(_BASE_TIMEOUT, n * _STRUCTURE_SECS_PER_PAGE)
    logger.debug(
        "structure timeout doc=%s pages=%d timeout=%ds", document_id, n, timeout
    )
    return timeout


# ── Per-phase helpers (run in thread pool) ───────────────────────────────────

def _trigger_phase(phase: str, document_id: str) -> tuple[str, str | None, bool]:
    """
    Insert a job row (or attach to one already running), update document
    status, return (job_id, storage_path, already_running).

    ``already_running`` is True when a queued/running job of the same
    type already exists for this document — the caller must NOT launch
    another executor; the existing one will drive progress.  This is
    the idempotency guard that prevents duplicate parallel ingestions
    when the SSE endpoint is re-opened mid-flight (frontend reconnect,
    React strict-mode double-mount, user retry, etc.).

    Runs in a thread via asyncio.to_thread.
    """
    with get_db() as conn:
        doc_row = conn.execute(
            "SELECT * FROM documents WHERE id = %s",
            (document_id,),
        ).fetchone()
        if not doc_row:
            raise RuntimeError(f"Document '{document_id}' not found.")

        existing = conn.execute(
            """
            SELECT id
            FROM jobs
            WHERE document_id = %s
              AND job_type    = %s
              AND status IN ('queued', 'running')
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (document_id, _JOB_TYPES[phase]),
        ).fetchone()
        if existing:
            return str(existing["id"]), doc_row.get("storage_path"), True

        job_row = conn.execute(
            """
            INSERT INTO jobs (id, document_id, job_type, status, progress, message)
            VALUES (gen_random_uuid(), %s, %s, 'queued', 0, %s)
            RETURNING *
            """,
            (document_id, _JOB_TYPES[phase], _QUEUED_MESSAGES[phase]),
        ).fetchone()

        conn.execute(
            "UPDATE documents SET status = %s, updated_at = NOW() WHERE id = %s",
            (_INTERIM_STATUS[phase], document_id),
        )

    return str(job_row["id"]), doc_row.get("storage_path"), False


def _execute_phase(phase: str, job_id: str, document_id: str, file_path: str | None) -> None:
    """Run the synchronous job-runner for the given phase. Runs in thread pool."""
    dispatch = {
        "process":     lambda: run_ingestion_job(job_id, document_id, file_path),
        "structure":   lambda: run_structuring_job(job_id, document_id),
        "reconstruct": lambda: run_reconstruction_job(job_id, document_id),
        "chunk":       lambda: run_chunking_job(job_id, document_id),
        "embed":       lambda: run_embedding_job(job_id, document_id),
    }
    dispatch[phase]()


def _poll_job(job_id: str) -> dict:
    """Fetch current job row from DB. Runs in thread pool."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT status, progress, error FROM jobs WHERE id = %s",
            (job_id,),
        ).fetchone()
    if not row:
        raise RuntimeError(f"Job '{job_id}' disappeared from DB.")
    return dict(row)


# ── Async phase runner ────────────────────────────────────────────────────────

async def _run_phase(phase: str, idx: int, document_id: str) -> AsyncGenerator[str, None]:
    yield _sse("phase_start", {
        "phase": phase,
        "phase_index": idx,
        "total_phases": len(PHASES),
    })

    # Create job record (quick DB write, done in thread to avoid blocking loop)
    job_id, file_path, already_running = await asyncio.to_thread(
        _trigger_phase, phase, document_id
    )

    # Idempotency: if another request already owns the executor for
    # this (document, phase), we poll without launching a second one.
    job_task: asyncio.Future | None = None
    if already_running:
        logger.info(
            "attaching to existing %s job %s for doc %s (no new executor)",
            phase, job_id, document_id,
        )
    else:
        loop = asyncio.get_running_loop()
        job_task = loop.run_in_executor(
            None, _execute_phase, phase, job_id, document_id, file_path
        )

    timeout_secs = _phase_timeout(phase, document_id)
    deadline = time.monotonic() + timeout_secs
    last_progress = -1

    while time.monotonic() < deadline:
        job = await asyncio.to_thread(_poll_job, job_id)
        progress = job["progress"]
        status = job["status"]

        if progress != last_progress:
            last_progress = progress
            yield _sse("phase_progress", {
                "phase": phase,
                "status": status,
                "progress": progress,
            })

        if status == "completed":
            yield _sse("phase_done", {
                "phase": phase,
                "document_id": document_id,
                "status": _DONE_STATUS[phase],
            })
            return

        if status == "failed":
            raise RuntimeError(job.get("error") or f"Phase '{phase}' failed.")

        # Check if thread finished without updating status (shouldn't happen, but safe).
        # Only reachable when this request owns the executor — attached
        # requests (job_task is None) rely purely on DB status polling.
        if job_task is not None and job_task.done():
            exc = job_task.exception()
            if exc:
                raise exc
            # Do one final poll before declaring done
            job = await asyncio.to_thread(_poll_job, job_id)
            if job["status"] == "completed":
                yield _sse("phase_done", {
                    "phase": phase,
                    "document_id": document_id,
                    "status": _DONE_STATUS[phase],
                })
                return
            raise RuntimeError(
                job.get("error") or f"Phase '{phase}' exited without completing."
            )

        await asyncio.sleep(0.5)

    raise RuntimeError(f"Phase '{phase}' timed out after {timeout_secs}s.")


# ── Route ─────────────────────────────────────────────────────────────────────

@router.get("/sessions/{session_id}/documents/{document_id}/process-stream")
async def process_stream(
    session_id: str,
    document_id: str,
    request: Request,
) -> StreamingResponse:
    """
    Stream the full 5-phase processing pipeline as SSE.
    Client disconnect cancels the stream (background job continues to completion).
    """
    start_time = time.monotonic()
    current_phase = "init"

    async def generate() -> AsyncGenerator[str, None]:
        nonlocal current_phase
        try:
            with get_db() as conn:
                doc_row = conn.execute(
                    "SELECT status FROM documents WHERE id = %s AND session_id = %s",
                    (document_id, session_id),
                ).fetchone()
            if not doc_row:
                raise RuntimeError(f"Document '{document_id}' not found in session '{session_id}'.")

            start_idx = _phase_start_index_for_status(doc_row["status"])
            if start_idx >= len(PHASES):
                yield _sse("pipeline_done", {
                    "document_id": document_id,
                    "final_status": "embedded",
                })
                return

            for idx, phase in enumerate(PHASES[start_idx:], start=start_idx):
                current_phase = phase
                if await request.is_disconnected():
                    logger.info("Client disconnected before phase %s for doc %s", phase, document_id)
                    return

                async for chunk in _run_phase(phase, idx, document_id):
                    yield chunk

            elapsed_ms = round((time.monotonic() - start_time) * 1000)
            logger.info(
                "pipeline_complete document_id=%s duration_ms=%d", document_id, elapsed_ms
            )
            yield _sse("pipeline_done", {
                "document_id": document_id,
                "final_status": "embedded",
            })

        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception(
                "Pipeline error for document %s at phase %s: %s",
                document_id, current_phase, exc,
            )
            yield _sse("pipeline_error", {"phase": current_phase, "error": str(exc)})

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
