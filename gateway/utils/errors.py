"""Normalise exceptions from backend calls into JSON responses."""

import logging

import httpx
from fastapi.responses import JSONResponse

logger = logging.getLogger("gateway.errors")


def backend_error(exc: Exception) -> JSONResponse:
    if isinstance(exc, httpx.ConnectError):
        return JSONResponse(
            status_code=503,
            content={"error": {"code": "backend_unavailable", "message": "Backend service is unreachable."}},
        )
    if isinstance(exc, httpx.TimeoutException):
        return JSONResponse(
            status_code=504,
            content={"error": {"code": "backend_timeout", "message": "Backend request timed out."}},
        )
    logger.exception("Unexpected gateway error")
    return JSONResponse(
        status_code=502,
        content={"error": {"code": "bad_gateway", "message": str(exc)}},
    )
