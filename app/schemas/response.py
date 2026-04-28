"""Agent-layer wire contracts.

After the flatten refactor, the agent layer is a single responder
service. Only a handful of dataclasses + string enums survive:

  * :class:`Citation`  — one page+section reference inside a Response
  * :class:`Response`  — responder output
  * :class:`OutputType` — artifact-type string enum (drives the
    canonical wire shape in docs/api.md §6.6)
  * :class:`EventType` — SSE event type strings

No external dependencies so tests can round-trip the contracts without
a live stack.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class OutputType(str, Enum):
    """Artifact-type strings used on the SSE wire and in storage."""
    TEXT               = "text"
    FLOWCHART          = "flowchart"
    DIAGRAM_STRUCTURAL = "diagram_structural"
    DIAGRAM_SPATIAL    = "diagram_spatial"
    CALCULATOR         = "calculator"
    CONFIGURATOR       = "configurator"
    CARD               = "card"
    TABLE              = "table"
    # Interactive procedural artifact — ordered steps with prev/next
    # navigation and an inline page-image preview per step.  Setup +
    # operating-instruction intents emit this instead of plain text
    # so the user can step through the procedure rather than read a
    # wall of markdown.  Frontend renderer: ``StepperArtifact``.
    STEPPER            = "stepper"


class EventType(str, Enum):
    """SSE event types the responder emits."""
    PLAN          = "plan"
    EVIDENCE      = "evidence"
    TOKEN         = "token"
    ARTIFACT      = "artifact"
    CLARIFICATION = "clarification"
    SUGGESTIONS   = "suggestions"
    DONE          = "done"
    ERROR         = "error"


@dataclass
class Citation:
    """One page + section reference inside a Response."""
    page: int
    section: str
    chunk_id: str | None = None
    document_id: str | None = None


@dataclass
class Response:
    """Responder output."""
    answer_text: str
    citations: list[Citation] = field(default_factory=list)
    artifact_payload: dict[str, Any] | None = None   # shape depends on artifact_type
    safety_notes: list[str] = field(default_factory=list)
    confidence_band: str = "medium"                  # "high" | "medium" | "low"
    skill_used: str = ""
    intent: str = ""

    def to_dict(self) -> dict:
        return {
            "answer_text":      self.answer_text,
            "citations":        [asdict(c) for c in self.citations],
            "artifact_payload": self.artifact_payload,
            "safety_notes":     list(self.safety_notes),
            "confidence_band":  self.confidence_band,
            "skill_used":       self.skill_used,
            "intent":           self.intent,
        }


__all__ = ["Citation", "EventType", "OutputType", "Response"]
