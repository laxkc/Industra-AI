"""Normalise backend responses and exceptions into the gateway error shape."""

import logging
from typing import Any

import httpx
from fastapi.responses import JSONResponse

logger = logging.getLogger("gateway.errors")


_CODE_BY_STATUS: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    415: "unsupported_media_type",
    422: "unprocessable",
}


def normalize_response_body(resp: httpx.Response) -> Any:
    """
    Return ``resp``'s body as Python data.

    For 4xx/5xx responses, coerce the body to the gateway error shape
    ``{"error": {"code": ..., "message": ...}}``.  If the body is already
    in gateway shape, forward as-is.  2xx bodies pass through unchanged.
    """
    if not resp.content:
        return None
    try:
        body = resp.json()
    except Exception:
        if resp.status_code >= 400:
            return {
                "error": {
                    "code": "backend_error",
                    "message": resp.text or "Unknown error",
                }
            }
        return resp.text

    if resp.status_code < 400:
        return body

    # Already normalised
    if isinstance(body, dict) and "error" in body and isinstance(body["error"], dict):
        return body

    detail = body.get("detail") if isinstance(body, dict) else None
    return {
        "error": {
            "code": _CODE_BY_STATUS.get(resp.status_code, "backend_error"),
            "message": detail if isinstance(detail, str) else str(body),
        }
    }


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
