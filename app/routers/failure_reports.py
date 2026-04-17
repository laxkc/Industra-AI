"""
HTTP router for the failure-report flow.

Three endpoints:

  POST   /failure-reports           — create a 👎 report
  GET    /failure-reports           — list open reports (weekly triage)
  PATCH  /failure-reports/{id}      — update status / triage notes

All payloads use Pydantic schemas from :mod:`app.schemas.failure_report`.
"""

from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, HTTPException, Query

from app.schemas.failure_report import (
    FailureReportCreate,
    FailureReportResponse,
    FailureReportUpdate,
)
from app.services import failure_reports as svc

router = APIRouter(prefix="/failure-reports", tags=["failure-reports"])
logger = logging.getLogger(__name__)


def _row_to_response(row: dict) -> FailureReportResponse:
    return FailureReportResponse(
        id=row["id"],
        session_id=row["session_id"],
        query_id=row.get("query_id"),
        question=row["question"],
        answer=row["answer"],
        user_comment=row.get("user_comment"),
        suggested_page=row.get("suggested_page"),
        reason_code=row.get("reason_code"),
        status=row.get("status", "open"),
        created_at=row["created_at"] if isinstance(row["created_at"], datetime)
                   else datetime.fromisoformat(str(row["created_at"])),
    )


@router.post("", response_model=FailureReportResponse, status_code=201)
def create_failure_report(body: FailureReportCreate) -> FailureReportResponse:
    """Persist a new 👎 feedback row."""
    try:
        row = svc.create(
            session_id=body.session_id,
            question=body.question,
            answer=body.answer,
            query_id=body.query_id,
            user_comment=body.user_comment,
            suggested_page=body.suggested_page,
            reason_code=body.reason_code,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _row_to_response(row)


@router.get("", response_model=list[FailureReportResponse])
def list_failure_reports(
    limit: int = Query(default=50, ge=1, le=500),
    open_only: bool = Query(default=True),
) -> list[FailureReportResponse]:
    """List failure reports. Defaults to open reports for the triage queue."""
    rows = svc.list_open(limit=limit) if open_only else svc.list_since("1970-01-01", limit=limit)
    return [_row_to_response(r) for r in rows]


@router.patch("/{report_id}", response_model=FailureReportResponse)
def update_failure_report(report_id: str, body: FailureReportUpdate) -> FailureReportResponse:
    """Update a report's status or triage notes. Used by the weekly pass."""
    try:
        row = svc.update_status(
            report_id,
            status=body.status,
            triage_notes=body.triage_notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if row is None:
        raise HTTPException(status_code=404, detail="failure_report not found")
    return _row_to_response(row)
