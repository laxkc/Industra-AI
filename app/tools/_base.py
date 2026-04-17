"""
Shared base types for every tool under :mod:`app.tools`.

A tool always returns a :class:`ToolResult`.  Callers inspect ``.status``
before reading ``.payload``:

  * ``HIT`` — exact match from the data layer; ``payload`` is a dict shaped
    per the tool, ``provenance`` names the source file + source_page(s).
  * ``MISS`` — lookup succeeded but no row matched.  ``payload`` is ``None``,
    ``error`` holds an explanation + optional ``suggestions`` (nearest rows).
  * ``INPUT_OUT_OF_RANGE`` — the caller passed something outside the
    published envelope for this machine (e.g. amperage 500 A on a 220-A
    welder).  Never coerced silently.

No tool raises on bad input — the orchestrator decides whether to retry or
clarify.  Raising would make the SSE event stream brittle.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


# ── Status enum ──────────────────────────────────────────────────────────────

class ToolStatus(str, Enum):
    HIT = "hit"
    MISS = "miss"
    INPUT_OUT_OF_RANGE = "input_out_of_range"


# Re-exported constants so call-sites can write ``ToolResult(status=HIT, ...)``
# rather than importing the enum.
HIT = ToolStatus.HIT
MISS = ToolStatus.MISS
INPUT_OUT_OF_RANGE = ToolStatus.INPUT_OUT_OF_RANGE


# ── Error payload ────────────────────────────────────────────────────────────

@dataclass
class ToolError:
    """Explains a non-HIT status.  Always human-readable."""
    code: str                       # snake_case identifier: "no_match", "voltage_out_of_range", etc.
    message: str                    # single-sentence explanation suitable for a user
    suggestions: list[dict] = field(default_factory=list)   # nearest rows, approximate matches


# ── Provenance ───────────────────────────────────────────────────────────────

@dataclass
class Provenance:
    """
    Every HIT must ship provenance so the Verifier (Phase 4) can confirm
    the answer is grounded in an actual page of the manual.
    """
    source_doc: str                 # e.g. "owner-manual"
    source_pages: list[int]         # usually one; troubleshooting answers may span
    source_sections: list[str]      # matching sections
    data_file: str                  # e.g. "data/duty_cycle_curves.json"
    data_version: int               # the file's _meta.version at lookup time


# ── ToolResult (top-level) ───────────────────────────────────────────────────

@dataclass
class ToolResult:
    status: ToolStatus
    tool_name: str
    payload: dict[str, Any] | None = None
    provenance: Provenance | None = None
    error: ToolError | None = None

    def is_hit(self) -> bool:
        return self.status == HIT

    def to_dict(self) -> dict:
        """
        JSON-friendly form for SSE events, logs, and the answerer context.
        """
        out: dict[str, Any] = {
            "status": self.status.value,
            "tool": self.tool_name,
            "payload": self.payload,
        }
        if self.provenance is not None:
            out["provenance"] = {
                "source_doc":      self.provenance.source_doc,
                "source_pages":    list(self.provenance.source_pages),
                "source_sections": list(self.provenance.source_sections),
                "data_file":       self.provenance.data_file,
                "data_version":    self.provenance.data_version,
            }
        if self.error is not None:
            out["error"] = {
                "code":        self.error.code,
                "message":     self.error.message,
                "suggestions": list(self.error.suggestions),
            }
        return out
