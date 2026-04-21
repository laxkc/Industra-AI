"""
Canonical error envelope for the public API.

Every 4xx/5xx response shape from the API is ``{"error": {"code", "message"}}``
per ``docs/api.md §5``. FastAPI's default HTTPException body uses
``{"detail": "..."}``. This module wires a single exception handler that
normalises to the canonical shape so the app can keep raising
``HTTPException`` freely without drifting from the documented contract.
"""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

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
