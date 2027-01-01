"""FastAPI routes for report generation jobs."""

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response, status
from fastapi.responses import FileResponse

from app.models.job import (
    InvalidStateTransitionError,
    JobCreateRequest,
    JobResponse,
    JobStatus,
)
from app.services.job_service import (
    JobNotCompletedError,
    JobNotFoundError,
    JobService,
    UnsafeReportPathError,
)

router = APIRouter(prefix="/reports", tags=["reports"])


def get_job_service() -> JobService:
    """Create a JobService instance."""
    return JobService()


@router.post("", response_model=JobResponse, status_code=status.HTTP_202_ACCEPTED)
def submit_report(payload: JobCreateRequest, response: Response) -> JobResponse:
    """Submit a report generation job (returns 202 for new job, 200 if duplicate)."""
    service = get_job_service()
    job, created = service.submit_job(
        payload.report_type,
        payload.week_start_date,
        priority=payload.priority,
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return service.build_job_response(job)


@router.get("", response_model=list[JobResponse])
def list_reports(
    job_status: Optional[JobStatus] = Query(default=None, alias="status"),
) -> list[JobResponse]:
    """List all report jobs, optionally filtered by status."""
    service = get_job_service()
    jobs = service.list_jobs(status=job_status)
    return [service.build_job_response(job) for job in jobs]


@router.get("/dead-letter", response_model=list[JobResponse])
def list_dead_letter_reports() -> list[JobResponse]:
    """List all jobs that have exceeded max retries and moved to dead-letter."""
    service = get_job_service()
    jobs = service.get_dead_letter_jobs()
    return [service.build_job_response(job) for job in jobs]


@router.get("/{job_id}", response_model=JobResponse)
def get_report_status(job_id: UUID) -> JobResponse:
    """Get the current status and metadata of a report job."""
    service = get_job_service()
    try:
        job = service.get_job(job_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return service.build_job_response(job)


@router.get("/{job_id}/download")
def download_report(job_id: UUID) -> FileResponse:
    """Download the generated report file for a completed job."""
    service = get_job_service()
    try:
        file_path = service.get_report_file_path(job_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (JobNotCompletedError, UnsafeReportPathError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return FileResponse(
        path=str(file_path),
        filename=file_path.name,
        media_type="text/plain",
    )


@router.post("/{job_id}/retry", response_model=JobResponse)
def retry_report(job_id: UUID) -> JobResponse:
    """Retry a failed report job."""
    service = get_job_service()
    try:
        job = service.retry_job(job_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return service.build_job_response(job)


@router.post("/{job_id}/cancel", response_model=JobResponse)
def cancel_report(job_id: UUID) -> JobResponse:
    """Cancel a pending, processing, or failed report job."""
    service = get_job_service()
    try:
        job = service.cancel_job(job_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return service.build_job_response(job)
