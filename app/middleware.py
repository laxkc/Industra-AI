"""HTTP-boundary middleware + error-envelope handlers.

Two concerns, one file:

1. :class:`APIKeyMiddleware` — gates every request except
   ``GET /api/health`` behind ``X-API-Key`` when
   ``API_KEY_SECRET`` is set. Unset = dev mode = bypassed.

2. :func:`register_error_handlers` — normalises every 4xx/5xx
   response to the canonical ``{"error": {"code", "message"}}``
   envelope documented in ``docs/api.md §5``.

Both run at the same layer (the outer HTTP boundary) so they live
in one module.
"""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import API_KEY_SECRET


# ── API-key middleware ──────────────────────────────────────────────────────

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


# ── Error-envelope handlers ─────────────────────────────────────────────────

_CODE_BY_STATUS: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "unprocessable",
    500: "internal_error",
}


def _body(status_code: int, detail: Any) -> dict:
    if isinstance(detail, dict) and "error" in detail and isinstance(detail["error"], dict):
        return detail
    message = detail if isinstance(detail, str) else str(detail)
    return {
        "error": {
            "code": _CODE_BY_STATUS.get(status_code, "error"),
            "message": message,
        }
    }


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(_req: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=_body(exc.status_code, exc.detail))

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(_req: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "unprocessable", "message": str(exc.errors())}},
        )


__all__ = ["APIKeyMiddleware", "register_error_handlers"]
