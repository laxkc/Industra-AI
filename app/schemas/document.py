from datetime import datetime

from pydantic import BaseModel


class DocumentResponse(BaseModel):
    """Mirrors web/lib/types.ts → DocumentResponse."""

    document_id: str
    session_id: str | None
    original_filename: str
    mime_type: str
    status: str
    latest_version_id: str | None
    created_at: datetime
    updated_at: datetime
    last_error: str | None


class ProcessResponse(BaseModel):
    """Mirrors web/lib/types.ts → ProcessResponse."""

    document_id: str
    job_id: str
    status: str
    queue: str
