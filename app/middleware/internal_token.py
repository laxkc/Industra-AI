"""
Internal token middleware.

The app is an internal service behind the gateway. When ``INTERNAL_TOKEN`` is
set in the environment, every request except ``GET /health`` must carry
``X-Internal-Token: <token>``. This prevents callers from bypassing the
gateway by hitting the app's port directly.

When ``INTERNAL_TOKEN`` is unset (dev mode) the middleware is a no-op.
"""

import hmac
import os

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

_INTERNAL_TOKEN: str | None = os.getenv("INTERNAL_TOKEN")

# Paths exempt from the check — liveness probes must work without the token.
_PUBLIC_PATHS: frozenset[str] = frozenset({"/health"})


class InternalTokenMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        if not _INTERNAL_TOKEN:
            return await call_next(request)

        if request.url.path in _PUBLIC_PATHS:
            return await call_next(request)

        presented = request.headers.get("X-Internal-Token", "").strip()
        if not presented or not hmac.compare_digest(
            presented.encode(), _INTERNAL_TOKEN.encode()
        ):
            return JSONResponse(
                status_code=401,
                content={
                    "error": {
                        "code": "missing_internal_token",
                        "message": "This endpoint is internal. Route requests through the gateway.",
                    }
                },
            )

        return await call_next(request)
