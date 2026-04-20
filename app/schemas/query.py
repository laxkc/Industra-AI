from pydantic import BaseModel


class Artifact(BaseModel):
    """Phase 10 — Rich interactive artifact attached to an answer.

    Phase T widens ``content`` to ``str | dict`` so pydantic accepts
    every canonical shape documented in ``docs/api.md §6.6``:

      - ``flowchart`` / ``diagram`` / ``text`` → ``content`` is a
        Mermaid / markdown string.
      - ``calculator`` / ``configurator`` / ``card`` → ``content`` is
        a typed dict with variant-specific keys.

    Lists / ints / bools are still rejected (see
    ``tests/schemas/test_artifact_accepts_both_shapes.py``) — we keep
    the field stricter than ``Any`` so future drift fails at this
    boundary, not downstream.
    """

    artifact_type: str    # diagram | flowchart | calculator | configurator | card | text
    content: str | dict   # string for Mermaid/text variants; dict for typed variants
    title: str            # display label shown above the artifact in the UI


class QueryMatch(BaseModel):
    """Mirrors web/lib/types.ts → QueryMatch."""

    chunk_id: str
    document_id: str
    source_file: str
    score: float | None
    text: str
    chunk_type: str
    page_number: int
    section_heading: str
    image_path: str | None
    asset_id: str | None


class SessionQueryRequest(BaseModel):
    question: str
    document_ids: list[str]
    limit: int = 5


class SessionQueryResponse(BaseModel):
    """Mirrors web/lib/types.ts → SessionQueryResponse."""

    session_id: str
    question: str
    answer: str
    queried_document_ids: list[str]
    matches: list[QueryMatch]
    # Phase 9 enrichments
    pages_cited: list[int] = []
    sections_cited: list[str] = []
    has_diagrams: bool = False
    confidence: str = "low"
    image_paths: list[str] = []
    context_truncated: bool = False
    # Phase 10 — rich interactive artifact
    artifact: Artifact | None = None


class SessionQueryHistoryItem(BaseModel):
    """Mirrors web/lib/types.ts → SessionQueryHistoryItem. Full rich context preserved."""

    query_id: str
    session_id: str
    document_id: str | None
    question: str
    answer: str
    status: str
    created_at: str
    # Rich fields persisted alongside the answer
    confidence: str = "low"
    pages_cited: list[int] = []
    sections_cited: list[str] = []
    has_diagrams: bool = False
    image_paths: list[str] = []
    context_truncated: bool = False
    artifact: Artifact | None = None
    matches: list[QueryMatch] = []
    # Phase Q — conversation-history fidelity.  All nullable so pre-
    # Phase-Q rows (which lack the columns) validate cleanly.  See
    # docs/api.md §6.5 for the shape guarantees.
    plan: dict | None = None
    verdict: dict | None = None
    tool_calls: list[dict] | None = None
    evidence: dict | None = None
    skill_used: str | None = None
    event_log: list[dict] | None = None


class SessionQueryHistoryResponse(BaseModel):
    """Mirrors web/lib/types.ts → SessionQueryHistoryResponse."""

    session_id: str
    queries: list[SessionQueryHistoryItem]
