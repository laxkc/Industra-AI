"""
Deterministic data-layer tools for the Prox agentic query path.

Each tool:
  * accepts structured input (dataclass or dict) validated against a schema,
  * reads from the versioned JSON files under ``data/`` — never the LLM,
  * returns a ``ToolResult`` that either contains an exact row + provenance or
    an error enum explaining why nothing was returned,
  * is pure and synchronous (no I/O beyond reading the cached JSON once).

These tools are called either (a) standalone via the CLI, (b) from the
Phase-2 answerer pre-step (``services/answerer.py``) when a query looks
numeric, or (c) from the Phase-3 Planner's ``tool_calls[]``.

The golden rule (refactor plan §6.4): **the LLM never invents numeric
values.**  If the tool returns ``MISS``, the caller must either ask a
clarifying question or admit the information is not in the manual.
"""

from app.tools._base import (  # re-export for convenience
    MISS,
    HIT,
    INPUT_OUT_OF_RANGE,
    ToolError,
    ToolResult,
)

__all__ = ["ToolResult", "ToolError", "HIT", "MISS", "INPUT_OUT_OF_RANGE"]
