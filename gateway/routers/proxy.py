"""
Generic reverse proxy for any path not handled by a dedicated router.
Forwards the request to the backend verbatim and streams back the response.
Handles both regular JSON responses and SSE streaming responses.
"""

import logging

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from gateway.config import BACKEND_URL
from gateway.utils.errors import backend_error

logger = logging.getLogger("gateway.proxy")
router = APIRouter()

_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]

# Headers that should not be forwarded to the backend
_HOP_BY_HOP = frozenset({
    "host", "connection", "transfer-encoding", "te", "trailers",
    "upgrade", "keep-alive", "proxy-connection", "x-api-key",
})


async def _proxy(request: Request, path: str):  # type: ignore[return]
    # Build forward headers (strip gateway-specific headers)
    forward_headers = {
        k: v for k, v in request.headers.items()
        if k.lower() not in _HOP_BY_HOP
    }

    url = f"{BACKEND_URL}/{path}"
    params = dict(request.query_params)
    body = await request.body()

    is_stream = "text/event-stream" in request.headers.get("accept", "")

    try:
        if is_stream:
            async def generate():
                async with httpx.AsyncClient(timeout=300.0) as client:
                    async with client.stream(
                        request.method,
                        url,
                        params=params,
                        headers=forward_headers,
                        content=body or None,
                        timeout=300.0,
                    ) as resp:
                        async for chunk in resp.aiter_raw():
                            yield chunk

            return StreamingResponse(
                generate(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        # Regular request
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.request(
                request.method,
                url,
                params=params,
                headers=forward_headers,
                content=body or None,
                timeout=60.0,
            )

        content_type = resp.headers.get("content-type", "")

        # Normalise 4xx/5xx error responses to gateway error shape
        if resp.status_code >= 400:
            try:
                body = resp.json()
                # If already normalised (has "error" key), forward as-is
                if "error" not in body:
                    detail = body.get("detail", str(body))
                    code_map = {404: "not_found", 422: "unprocessable", 409: "conflict"}
                    body = {"error": {
                        "code": code_map.get(resp.status_code, "backend_error"),
                        "message": detail if isinstance(detail, str) else str(detail),
                    }}
            except Exception:
                body = {"error": {"code": "backend_error", "message": resp.text or "Unknown error"}}
            return JSONResponse(content=body, status_code=resp.status_code)

        # Try to return JSON, else raw bytes
        if "json" in content_type:
            try:
                return JSONResponse(content=resp.json(), status_code=resp.status_code)
            except Exception:
                pass
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            media_type=content_type or "application/octet-stream",
        )

    except Exception as exc:
        return backend_error(exc)


@router.api_route("/{path:path}", methods=_METHODS)
async def proxy_fallback(path: str, request: Request):
    return await _proxy(request, path)
