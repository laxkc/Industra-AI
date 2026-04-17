"""
Pydantic schemas for the failure-report flow (§10.5 of the refactor plan).

A failure report is created every time a user presses 👎 on an answer or
submits the "Report wrong answer" modal.  The row captures enough
context (question, orchestrator plan, verdict, suggested-better-page)
for the weekly triage pass (§10.3) to promote it into the eval dataset.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class FailureReportCreate(BaseModel):
    """Input shape for ``POST /failure-reports``."""
    session_id:   str = Field(description="Session UUID the failure happened in.")
    query_id:     str | None = Field(default=None, description="session_queries.id if known.")
    question:     str
    answer:       str = Field(description="The answer the user marked wrong.")
    user_comment: str | None = Field(default=None, description="Optional free-text explanation.")
    suggested_page: int | None = Field(
        default=None,
        description="Page the user thinks the answer should have cited instead.",
    )
    reason_code:  str | None = Field(
        default=None,
        description=(
            "Optional short category the frontend emits: "
            "'wrong_value' | 'missing_citation' | 'paraphrased_safety' | 'wrong_intent' | 'other'."
        ),
    )


class FailureReportResponse(BaseModel):
    """Row returned from the API."""
    id:            str
    session_id:    str
    query_id:      str | None
    question:      str
    answer:        str
    user_comment:  str | None
    suggested_page: int | None
    reason_code:   str | None
    status:        str                           # "open" | "triaged" | "fixed"
    created_at:    datetime


class FailureReportUpdate(BaseModel):
    """PATCH body — used by the weekly triage pass."""
    status:       str | None = None              # "triaged" | "fixed" | "open"
    triage_notes: str | None = None
