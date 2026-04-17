"""Helpers for gateway → backend calls."""

from gateway.config import INTERNAL_TOKEN


def internal_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    """
    Return the headers dict for a gateway → app httpx call.

    Always injects ``X-Internal-Token`` when ``INTERNAL_TOKEN`` is set,
    so the app's ``InternalTokenMiddleware`` admits the request. Dev mode
    (unset token) returns ``extra`` as-is, or an empty dict.
    """
    headers: dict[str, str] = dict(extra or {})
    if INTERNAL_TOKEN:
        headers["X-Internal-Token"] = INTERNAL_TOKEN
    return headers
