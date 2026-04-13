from fastapi import APIRouter, HTTPException

from app.database import get_db
from app.schemas.job import JobResponse

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("/{job_id}", response_model=JobResponse)
def get_job(job_id: str) -> JobResponse:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM jobs WHERE id = %s",
            (job_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Job not found")

        return JobResponse(
            job_id=str(row["id"]),
            document_id=str(row["document_id"]) if row["document_id"] else None,
            job_type=row["job_type"],
            status=row["status"],
            progress=row["progress"],
            message=row["message"],
            error=row["error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
