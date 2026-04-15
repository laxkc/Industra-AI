from pydantic import BaseModel


class Artifact(BaseModel):
    """Phase 10 — Rich interactive artifact attached to an answer."""

    artifact_type: str    # diagram | flowchart | calculator | configurator | card | text
    content: str          # Mermaid string | React JSX string | JSON string | empty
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


class SessionQueryHistoryResponse(BaseModel):
    """Mirrors web/lib/types.ts → SessionQueryHistoryResponse."""

    session_id: str
    queries: list[SessionQueryHistoryItem]
