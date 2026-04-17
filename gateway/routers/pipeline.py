"""
Pipeline orchestrator router.

POST /api/sessions/:id/documents
    Upload a file to the backend, then return document_id.
    Returns HTTP 202 with document JSON.

GET  /api/sessions/:id/documents/:doc_id/process-stream  (SSE)
    Chains all 5 processing phases, streaming progress events to the client.

SSE event schema (emitted to client)
--------------------------------------
event: phase_start
data: {"phase":"process","phase_index":0,"total_phases":5}

event: phase_progress
data: {"phase":"process","status":"running","progress":40}

event: phase_done
data: {"phase":"process","document_id":"...","status":"structured"}

event: pipeline_done
data: {"document_id":"...","final_status":"embedded"}

event: pipeline_error
data: {"phase":"process","error":"..."}

Backend job SSE format (received from :8000)
--------------------------------------------
data: {"event":"update","status":"running","progress":50,...}
data: {"event":"done","status":"completed"}
"""

import asyncio
import json
import logging
import time
from typing import AsyncGenerator

import httpx
from fastapi import APIRouter, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse

from gateway.config import BACKEND_URL
from gateway.utils.backend import internal_headers
from gateway.utils.cache import cache
from gateway.utils.errors import backend_error, normalize_response_body

logger = logging.getLogger("gateway.pipeline")
router = APIRouter()

PHASES: list[str] = ["process", "structure", "reconstruct", "chunk", "embed"]
PIPELINE_TIMEOUT = 300  # seconds per phase (some phases are slow)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _run_phase(
    phase: str,
    phase_index: int,
    document_id: str,
) -> AsyncGenerator[str, None]:
    """
    POST the phase trigger, then POLL GET /jobs/:id every second until
    the job reaches completed/failed. Yields gateway SSE progress events.
    Polling is more reliable than proxying the backend's own SSE stream.
    """
    yield _sse("phase_start", {
        "phase": phase,
        "phase_index": phase_index,
        "total_phases": len(PHASES),
    })

    # Trigger phase
    async with httpx.AsyncClient(timeout=30.0) as client:
        trigger_resp = await client.post(
            f"{BACKEND_URL}/documents/{document_id}/{phase}",
            headers=internal_headers(),
            timeout=30.0,
        )
    if trigger_resp.status_code >= 400:
        raise RuntimeError(
            f"Phase '{phase}' trigger returned HTTP {trigger_resp.status_code}: {trigger_resp.text}"
        )

    job_id: str = trigger_resp.json()["job_id"]

    # Map phase → expected document status
    phase_to_status = {
        "process": "ready",
        "structure": "structured",
        "reconstruct": "reconstructed",
        "chunk": "chunked",
        "embed": "embedded",
    }

    deadline = time.monotonic() + PIPELINE_TIMEOUT
    last_progress = -1

    while time.monotonic() < deadline:
        async with httpx.AsyncClient(timeout=10.0) as client:
            job_resp = await client.get(f"{BACKEND_URL}/jobs/{job_id}", headers=internal_headers())

        if job_resp.status_code != 200:
            raise RuntimeError(f"Failed to poll job {job_id}: HTTP {job_resp.status_code}")

        job = job_resp.json()
        status: str = job.get("status", "")
        progress: int = job.get("progress", 0)

        # Only emit progress events when something changed
        if progress != last_progress:
            last_progress = progress
            yield _sse("phase_progress", {
                "phase": phase,
                "status": status,
                "progress": progress,
            })

        if status == "completed":
            result_status = phase_to_status.get(phase, "ready")
            yield _sse("phase_done", {
                "phase": phase,
                "document_id": document_id,
                "status": result_status,
            })
            return
        if status == "failed":
            yield _sse("phase_done", {
                "phase": phase,
                "document_id": document_id,
                "status": "failed",
            })
            raise RuntimeError(job.get("error") or job.get("message") or f"Phase '{phase}' failed.")

        await asyncio.sleep(1)

    raise RuntimeError(f"Phase '{phase}' timed out after {PIPELINE_TIMEOUT}s.")


# ── Routes ────────────────────────────────────────────────────────────────────

@router.post("/sessions/{session_id}/documents", status_code=202)
async def upload_document(session_id: str, file: UploadFile) -> JSONResponse:
    """Upload document to backend session; invalidate document cache."""
    content = await file.read()
    if not content:
        return JSONResponse(
            status_code=400,
            content={"error": {"code": "empty_file", "message": "Uploaded file is empty."}},
        )

    mime = file.content_type or "application/octet-stream"
    allowed_mimes = {"application/pdf", "text/plain", "application/octet-stream"}
    if mime not in allowed_mimes and not mime.startswith("text/"):
        return JSONResponse(
            status_code=415,
            content={"error": {"code": "unsupported_media_type", "message": f"MIME type '{mime}' is not supported."}},
        )

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{BACKEND_URL}/sessions/{session_id}/documents",
                files={"file": (file.filename or "upload", content, mime)},
                headers=internal_headers(),
            )
        if resp.status_code >= 400:
            return JSONResponse(content=normalize_response_body(resp), status_code=resp.status_code)

        # Invalidate session and document caches
        cache.invalidate_prefix(f"sessions:{session_id}")
        return JSONResponse(content=normalize_response_body(resp), status_code=202)
    except Exception as exc:
        return backend_error(exc)


@router.get("/sessions/{session_id}/documents/{document_id}/process-stream", response_model=None)
async def process_stream(session_id: str, document_id: str, request: Request) -> StreamingResponse:
    """
    Proxy the backend pipeline SSE stream.
    The backend route is responsible for resuming from the document's current phase.
    """
    async def generate() -> AsyncGenerator[str, None]:
        try:
            async with httpx.AsyncClient(timeout=None) as client:
                async with client.stream(
                    "GET",
                    f"{BACKEND_URL}/sessions/{session_id}/documents/{document_id}/process-stream",
                    headers=internal_headers(),
                ) as resp:
                    if resp.status_code >= 400:
                        body = await resp.aread()
                        raise RuntimeError(
                            f"Backend pipeline returned HTTP {resp.status_code}: {body.decode(errors='ignore')}"
                        )

                    async for chunk in resp.aiter_text():
                        if await request.is_disconnected():
                            logger.info("Client disconnected during proxied pipeline for document %s", document_id)
                            return
                        yield chunk

            cache.invalidate_prefix(f"sessions:{session_id}")
        except Exception as exc:
            logger.exception("Pipeline proxy error for document %s", document_id)
            yield _sse("pipeline_error", {"phase": "unknown", "error": str(exc)})

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
