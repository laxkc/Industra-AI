from pydantic import BaseModel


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


class SessionQueryHistoryItem(BaseModel):
    """Mirrors web/lib/types.ts → SessionQueryHistoryItem."""

    query_id: str
    session_id: str
    document_id: str | None
    question: str
    answer: str
    status: str
    created_at: str


class SessionQueryHistoryResponse(BaseModel):
    """Mirrors web/lib/types.ts → SessionQueryHistoryResponse."""

    session_id: str
    queries: list[SessionQueryHistoryItem]
