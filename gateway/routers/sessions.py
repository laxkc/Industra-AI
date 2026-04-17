"""
Sessions facade router.

GET  /api/sessions          → proxied as-is
POST /api/sessions          → proxied as-is
GET  /api/sessions/:id      → fan-out: GET /sessions/:id + GET /sessions/:id/documents
                              merged into enriched response; result cached for 5s
"""

import asyncio
import logging
from typing import Any

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from gateway.config import BACKEND_URL
from gateway.utils.backend import internal_headers
from gateway.utils.cache import cache
from gateway.utils.errors import backend_error, normalize_response_body

logger = logging.getLogger("gateway.sessions")
router = APIRouter()

_SESSION_TTL = 5  # seconds


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _get_session_raw(client: httpx.AsyncClient, session_id: str) -> tuple[int, Any]:
    resp = await client.get(f"{BACKEND_URL}/sessions/{session_id}", headers=internal_headers())
    return resp.status_code, resp.json()


async def _get_documents_raw(client: httpx.AsyncClient, session_id: str) -> tuple[int, Any]:
    resp = await client.get(f"{BACKEND_URL}/sessions/{session_id}/documents", headers=internal_headers())
    return resp.status_code, resp.json()


# ── Routes ────────────────────────────────────────────────────────────────────

@router.get("/sessions")
async def list_sessions(request: Request) -> JSONResponse:
    """Proxy session list as-is."""
    params = dict(request.query_params)
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(f"{BACKEND_URL}/sessions", params=params, headers=internal_headers())
            return JSONResponse(content=normalize_response_body(resp), status_code=resp.status_code)
    except Exception as exc:
        return backend_error(exc)


@router.post("/sessions")
async def create_session() -> JSONResponse:
    """Proxy session creation as-is; invalidate list cache."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(f"{BACKEND_URL}/sessions", headers=internal_headers())
            if resp.status_code in (200, 201):
                cache.invalidate_prefix("sessions:list")
            return JSONResponse(content=normalize_response_body(resp), status_code=resp.status_code)
    except Exception as exc:
        return backend_error(exc)


@router.get("/sessions/latest")
async def get_latest_session() -> JSONResponse:
    """Proxy the latest session as-is (no fan-out needed)."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(f"{BACKEND_URL}/sessions/latest", headers=internal_headers())
            return JSONResponse(content=normalize_response_body(resp), status_code=resp.status_code)
    except Exception as exc:
        return backend_error(exc)


@router.get("/sessions/{session_id}")
async def get_session(session_id: str) -> JSONResponse:
    """
    Fan-out: fetch session + documents in parallel, merge into enriched response.
    Result cached for SESSION_TTL seconds.
    """
    cache_key = f"sessions:{session_id}"
    cached = cache.get(cache_key)
    if cached is not None:
        return JSONResponse(content=cached, status_code=200)

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            (s_status, s_body), (d_status, d_body) = await asyncio.gather(
                _get_session_raw(client, session_id),
                _get_documents_raw(client, session_id),
            )

        if s_status == 404:
            return JSONResponse(
                status_code=404,
                content={"error": {"code": "not_found", "message": f"Session '{session_id}' not found."}},
            )
        if s_status >= 400:
            return JSONResponse(
                status_code=502,
                content={"error": {"code": "backend_error", "message": str(s_body)}},
            )
        if d_status >= 400:
            return JSONResponse(
                status_code=502,
                content={"error": {"code": "backend_error", "message": str(d_body)}},
            )

        documents: list[dict] = d_body.get("documents", [])
        enriched = {
            **s_body,
            "document_count": len(documents),
            "documents": documents,
        }
        cache.set(cache_key, enriched, ttl=_SESSION_TTL)
        return JSONResponse(content=enriched, status_code=200)

    except Exception as exc:
        return backend_error(exc)


@router.get("/sessions/{session_id}/documents")
async def list_documents(session_id: str) -> JSONResponse:
    """Proxy document list; cached for 3 s."""
    cache_key = f"sessions:{session_id}:documents"
    cached = cache.get(cache_key)
    if cached is not None:
        return JSONResponse(content=cached, status_code=200)
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(f"{BACKEND_URL}/sessions/{session_id}/documents", headers=internal_headers())
            body = normalize_response_body(resp)
            if resp.status_code == 200:
                cache.set(cache_key, body, ttl=3)
            return JSONResponse(content=body, status_code=resp.status_code)
    except Exception as exc:
        return backend_error(exc)
