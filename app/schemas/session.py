from datetime import datetime

from pydantic import BaseModel


class SessionResponse(BaseModel):
    """Mirrors web/lib/types.ts → SessionResponse."""

    session_id: str
    display_name: str
    status: str
    created_at: datetime
    updated_at: datetime
    last_error: str | None
    document_count: int
    ready_document_count: int
    failed_document_count: int
    # Included by GET /sessions/{id} so the frontend doesn't need a second call
    documents: list["DocumentResponse"] = []


class SessionDocumentsResponse(BaseModel):
    """Mirrors web/lib/types.ts → SessionDocumentsResponse."""

    session_id: str
    documents: list["DocumentResponse"]


# Imported here to avoid circular imports — DocumentResponse lives in document.py
from app.schemas.document import DocumentResponse  # noqa: E402

SessionDocumentsResponse.model_rebuild()
SessionResponse.model_rebuild()
