"""
Query proxy router.

POST /api/sessions/:id/query  (SSE)
    Proxies streaming query to backend, forwarding all SSE events.
    Returns 422 if no queryable documents exist for the session.
"""

import json
import logging
from typing import AsyncIterator

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from gateway.config import BACKEND_URL
from gateway.utils.backend import internal_headers

logger = logging.getLogger("gateway.query")
router = APIRouter()


@router.post("/sessions/{session_id}/query", response_model=None)
async def query_stream(session_id: str, request: Request) -> StreamingResponse | JSONResponse:
    """Proxy SSE query stream from backend."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "invalid_request", "message": "Request body must be valid JSON."}},
        )

    document_ids: list[str] = body.get("document_ids", [])
    question: str = body.get("question", "").strip()

    if not question:
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "missing_question", "message": "Field 'question' is required."}},
        )

    if not document_ids:
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "no_queryable_documents", "message": "No queryable document IDs provided."}},
        )

    async def generate() -> AsyncIterator[str]:
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                async with client.stream(
                    "POST",
                    f"{BACKEND_URL}/sessions/{session_id}/query/stream",
                    json=body,
                    headers=internal_headers(),
                    timeout=120.0,
                ) as resp:
                    if resp.status_code >= 400:
                        error_text = await resp.aread()
                        yield f"event: error\ndata: {error_text.decode()}\n\n"
                        return

                    async for line in resp.aiter_lines():
                        if await request.is_disconnected():
                            break
                        if line:
                            yield line + "\n"
                        else:
                            yield "\n"

        except httpx.ConnectError:
            yield 'event: error\ndata: {"code":"backend_unavailable","message":"Backend is unreachable."}\n\n'
        except Exception as exc:
            logger.exception("Query stream error for session %s", session_id)
            yield f'event: error\ndata: {json.dumps({"code":"gateway_error","message":str(exc)})}\n\n'

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
