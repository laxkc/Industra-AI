from datetime import datetime

from pydantic import BaseModel


class JobResponse(BaseModel):
    """Mirrors web/lib/types.ts → JobResponse."""

    job_id: str
    document_id: str | None
    job_type: str
    status: str
    progress: int
    message: str
    error: str | None
    created_at: datetime
    updated_at: datetime
