"""Per-turn SSE event factory."""
from __future__ import annotations

from typing import Any

Event = dict[str, Any]


def _ev(kind: str, **payload: Any) -> Event:
    return {"type": kind, "payload": payload}
