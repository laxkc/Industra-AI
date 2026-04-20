"""Phase Y-1 — pydantic schemas for the session memory layer.

Each namespace has a typed content schema.  Stored as JSONB in
``session_memory.content``; validated at every read + write so a
corrupted row surfaces at the boundary instead of breaking the
planner mid-turn.

The planner reads fields, never parses lines.  Phase Y v2 §Gap 3.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator


# Rolling-window caps to keep memory compact (4 KB row budget).
_MAX_RECENT_TOPICS = 5
_MAX_RECENT_RULES = 5

# Known namespaces.  The memory API rejects writes to any other name so
# rogue keys can't silently bloat the table.
NamespaceName = Literal["session_state", "document_context", "user_context"]
NAMESPACES: tuple[NamespaceName, ...] = ("session_state", "document_context", "user_context")


class SessionStateContent(BaseModel):
    """Primary namespace the planner reads every turn.

    Mirrors the v2 Gap-3 schema: typed fields so the planner can
    branch on ``last_intent`` / ``last_matched_rule`` / inherited
    ``last_parameters`` without string-parsing.
    """
    last_intent: str | None = None
    last_matched_rule: str | None = None
    last_output_type: str | None = None
    last_skill: str | None = None
    # Parameters extracted from the last turn's question (process /
    # material / thickness / voltage).  Used by the Y-4 follow-up
    # detector for inheritance.  Keys are axis names; values are
    # free-form but typically the chip-token values (e.g. "TIG").
    last_parameters: dict[str, str] = Field(default_factory=dict)
    last_artifact_accepted: bool = True
    last_updated: datetime | None = None
    # Rolling windows capped at 5 — oldest evicted on append.
    recent_topics: list[str] = Field(default_factory=list)
    recent_rules: list[str] = Field(default_factory=list)
    turn_count: int = 0

    @field_validator("recent_topics")
    @classmethod
    def _cap_topics(cls, v: list[str]) -> list[str]:
        return v[-_MAX_RECENT_TOPICS:]

    @field_validator("recent_rules")
    @classmethod
    def _cap_rules(cls, v: list[str]) -> list[str]:
        return v[-_MAX_RECENT_RULES:]


class DocumentContextContent(BaseModel):
    """Which document the session is currently focused on.  The
    planner uses this to backfill ``document_id`` when the orchestrator
    call omitted it (Phase Y-8)."""
    current_document_id: str | None = None
    document_name: str | None = None
    last_used: datetime | None = None
    chunk_count_at_scope: int = 0


class UserContextContent(BaseModel):
    """Stable preferences detected across many turns (Phase Y-10).
    Feature-flagged; never changes skill routing — only used for
    clarification pre-fill.
    """
    process_affinity: str | None = None
    artifact_preference: str | None = None
    verbosity_preference: Literal["brief", "normal", "verbose"] | None = None
    detected_from_n_turns: int = 0


# ── Namespace → model registry ─────────────────────────────────────────────

NAMESPACE_MODELS: dict[NamespaceName, type[BaseModel]] = {
    "session_state":    SessionStateContent,
    "document_context": DocumentContextContent,
    "user_context":     UserContextContent,
}


def model_for(namespace: str) -> type[BaseModel] | None:
    """Return the pydantic model for ``namespace`` or ``None`` when
    the name isn't a known namespace.  Used by the memory API to
    validate writes before they reach the DB."""
    return NAMESPACE_MODELS.get(namespace)  # type: ignore[arg-type]


# Size cap enforced on the encoded JSON at write time.  Not a hard
# number (pydantic models are lightweight) but a safety net against
# runaway rolling lists or free-form fields.
MAX_CONTENT_BYTES = 4096
