"""Anthropic-API integration boundary.

Two cohesive pieces:

- :mod:`.client` — the SDK wrapper exposing :func:`call_tool_use`,
  :func:`call_tool_use_with_memory`, and :func:`set_client` (used by tests
  to swap in a fake).
- :mod:`.memory_tool` — the per-session ``memory_20250818`` tool the
  responder loop registers when ``MEMORY_TOOL_ENABLED``.

Re-exports below preserve the historical ``from app import claude`` and
``from app.memory_tool import …`` import paths.
"""
# ruff: noqa: F401
from __future__ import annotations

from .client import (
    UsageSink,
    _get_client,
    call_tool_use,
    call_tool_use_with_memory,
    set_client,
    turn_usage_sink,
)
from .memory_tool import SessionMemoryTool, cleanup_session_memory


__all__ = [
    "call_tool_use",
    "call_tool_use_with_memory",
    "set_client",
    "UsageSink",
    "turn_usage_sink",
    "SessionMemoryTool",
    "cleanup_session_memory",
]
