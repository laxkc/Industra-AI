"""
Public API-key middleware.

When ``API_KEY_SECRET`` is set, every request except ``GET /api/health``
must carry ``X-API-Key: <secret>``. When unset (dev mode) the middleware
is a no-op.
"""

import hmac

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import API_KEY_SECRET

_PUBLIC_PATHS: frozenset[str] = frozenset({"/api/health"})


class APIKeyMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        if not API_KEY_SECRET:
            return await call_next(request)

        if request.method == "OPTIONS":
            return await call_next(request)

        if request.url.path in _PUBLIC_PATHS:
            return await call_next(request)

        presented = request.headers.get("X-API-Key", "").strip()
        if not presented:
            return JSONResponse(
                status_code=401,
                content={"error": {"code": "missing_api_key", "message": "X-API-Key header is required."}},
            )

        if not hmac.compare_digest(presented.encode(), API_KEY_SECRET.encode()):
            return JSONResponse(
                status_code=401,
                content={"error": {"code": "invalid_api_key", "message": "The provided API key is invalid."}},
            )

        return await call_next(request)
