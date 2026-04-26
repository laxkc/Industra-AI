"""Parse Claude's tool_use response into structured fields.

Decode escapes, strip schema-leak tails, parse citations, and run
``normalise_artifact`` on any payload.  All transforms are pure — no I/O,
no Claude calls, no logger side effects beyond what the helpers themselves
emit.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.artifact import normalise_artifact
from app.schemas.response import Citation

from .text_helpers import (
    _decode_escapes,
    _is_empty_content,
    _normalise_section,
    _strip_schema_leak,
)


@dataclass
class Artifact:
    """Canonical artifact shape that the responder emits as part of the
    answer event.  Replaces the inline dict construction so the type is
    explicit at every consumer + producer site."""
    artifact_type: str
    content:       str | dict
    title:         str

    def to_event_payload(self) -> dict[str, Any]:
        """Render as the dict shape the SSE ``artifact`` event expects."""
        return {
            "artifact_type": self.artifact_type,
            "content":       self.content,
            "title":         self.title,
        }


@dataclass
class _ParsedResponse:
    """Structured view of Claude's tool_use response after escape-decode,
    schema-leak strip, citation parsing, and artifact normalisation."""
    answer_text:     str
    confidence_band: str
    safety_notes:    list[str] = field(default_factory=list)
    artifact_type:   str = "text"
    raw_artifact:    Any = None
    citations:       list[Citation] = field(default_factory=list)
    artifact_obj:    Artifact | None = None


def _parse_response(tool_input: dict, document_id: str | None) -> _ParsedResponse:
    """Decode escapes, strip schema-leak tails, parse citations, and run
    ``normalise_artifact`` on any payload.  Pure transform — no I/O."""
    raw_answer = str(tool_input.get("answer_text", "")).strip()
    answer_text, _ = _strip_schema_leak(_decode_escapes(raw_answer))
    confidence_band = str(tool_input.get("confidence_band", "medium")).strip().lower()
    safety_notes = [
        _strip_schema_leak(_decode_escapes(s))[0]
        for s in (tool_input.get("safety_notes") or [])
    ]
    artifact_type = str(tool_input.get("artifact_type", "text")).strip().lower()
    raw_artifact = tool_input.get("artifact_payload")

    citations: list[Citation] = []
    for c in tool_input.get("citations") or []:
        try:
            citations.append(Citation(
                page=int(c.get("page", 0)),
                # Normalise ingestion sentinels ("Untitled", "n/a", etc.)
                # to empty so the frontend renders ``Page N`` cleanly
                # instead of ``Page N · Untitled``.
                section=_normalise_section(c.get("section")),
                document_id=document_id,
            ))
        except Exception:
            continue

    artifact_obj: Artifact | None = None
    if artifact_type != "text" and raw_artifact is not None:
        canonical = normalise_artifact(artifact_type, raw_artifact)
        if canonical is not None and not _is_empty_content(canonical):
            artifact_obj = Artifact(
                artifact_type=artifact_type,
                content=canonical,
                title=f"{artifact_type.replace('_', ' ').title()}",
            )

    return _ParsedResponse(
        answer_text=answer_text,
        confidence_band=confidence_band,
        safety_notes=safety_notes,
        artifact_type=artifact_type,
        raw_artifact=raw_artifact,
        citations=citations,
        artifact_obj=artifact_obj,
    )
