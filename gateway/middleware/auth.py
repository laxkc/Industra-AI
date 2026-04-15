"""
API key authentication middleware.

When API_KEY_SECRET is set, every request except GET /api/health must carry
the header  X-API-Key: <secret>.

When API_KEY_SECRET is unset (dev mode) all requests pass through.
"""

import hmac
import logging

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from gateway.config import API_KEY_SECRET

logger = logging.getLogger("gateway.auth")

# Paths exempt from auth
_PUBLIC_PATHS: frozenset[str] = frozenset({"/api/health"})


class APIKeyMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        # Dev mode — auth disabled
        if not API_KEY_SECRET:
            return await call_next(request)

        # CORS preflight — always pass through so CORSMiddleware can respond
        if request.method == "OPTIONS":
            return await call_next(request)

        # Public paths skip auth
        if request.url.path in _PUBLIC_PATHS:
            return await call_next(request)

        raw_key = request.headers.get("X-API-Key", "").strip()

        if not raw_key:
            return JSONResponse(
                status_code=401,
                content={"error": {"code": "missing_api_key", "message": "X-API-Key header is required."}},
            )

        # Timing-safe comparison
        if not hmac.compare_digest(raw_key.encode(), API_KEY_SECRET.encode()):
            return JSONResponse(
                status_code=401,
                content={"error": {"code": "invalid_api_key", "message": "The provided API key is invalid."}},
            )

        return await call_next(request)
