import asyncio
import json

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app.database import get_db
from app.schemas.job import JobResponse

router = APIRouter(prefix="/jobs", tags=["jobs"])


def _row_to_job(row: dict) -> JobResponse:
    return JobResponse(
        job_id=str(row["id"]),
        document_id=str(row["document_id"]) if row["document_id"] else None,
        job_type=row["job_type"],
        status=row["status"],
        progress=row["progress"],
        message=row["message"],
        error=row["error"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


# ── GET /jobs/{job_id} ───────────────────────────────────────────────────────

@router.get("/{job_id}", response_model=JobResponse)
def get_job(job_id: str) -> JobResponse:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = %s", (job_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Job not found")
        return _row_to_job(row)


# ── GET /jobs/{job_id}/stream  (SSE) ─────────────────────────────────────────

@router.get("/{job_id}/stream")
async def stream_job(job_id: str) -> StreamingResponse:
    """
    Server-Sent Events stream for a single job.
    Emits a JSON payload every second until the job reaches
    'completed' or 'failed', then closes.
    Sends a heartbeat comment every 10s to keep proxies alive.
    """
    async def event_stream():
        ticks_since_heartbeat = 0
        while True:
            with get_db() as conn:
                row = conn.execute("SELECT * FROM jobs WHERE id = %s", (job_id,)).fetchone()

            if not row:
                yield f"data: {json.dumps({'event': 'error', 'message': 'Job not found'})}\n\n"
                return

            job = _row_to_job(row)
            payload = {
                "event": "update",
                **job.model_dump(),
            }
            yield f"data: {json.dumps(payload)}\n\n"

            if job.status in ("completed", "failed"):
                yield f"data: {json.dumps({'event': 'done', 'status': job.status})}\n\n"
                return

            await asyncio.sleep(1)
            ticks_since_heartbeat += 1
            if ticks_since_heartbeat >= 10:
                yield ": heartbeat\n\n"
                ticks_since_heartbeat = 0

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
