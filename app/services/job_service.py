"""Business logic service for report jobs."""

from datetime import date
from pathlib import Path
from typing import Optional
from uuid import UUID

import psycopg2

from app.models.job import Job, JobStatus, ReportType
from app.repositories.job_repository import JobRepository
from app.services.report_generator import get_reports_dir


def make_idempotency_key(report_type: ReportType | str, week_start_date: date | str) -> str:
    """Build a deterministic idempotency key for a report type and week (FR-07, NFR-04)."""
    rt = report_type.value if isinstance(report_type, ReportType) else str(report_type)
    week_str = (
        week_start_date.isoformat()
        if isinstance(week_start_date, date)
        else str(week_start_date)
    )
    return f"{rt}:{week_str}"


class JobNotFoundError(LookupError):
    """Raised when a job ID does not exist."""


class JobNotCompletedError(ValueError):
    """Raised when a report download is requested for a non-completed job."""


class UnsafeReportPathError(ValueError):
    """Raised when a job's result_path fails path traversal validation."""


class JobService:
    """Service layer coordinating job lifecycle operations."""

    def __init__(self, repository: Optional[JobRepository] = None) -> None:
        self.repository = repository or JobRepository()

    def submit_job(self, report_type: ReportType, week_start_date: date) -> tuple[Job, bool]:
        """
        Submit a report generation job with idempotency deduplication.
        Returns (job, True) if newly created, or (existing_job, False) if duplicate.
        """
        idempotency_key = make_idempotency_key(report_type, week_start_date)
        existing = self.repository.get_by_idempotency_key(idempotency_key)
        if existing is not None:
            return existing, False

        try:
            job = self.repository.create(report_type, week_start_date, idempotency_key)
            return job, True
        except psycopg2.IntegrityError:
            # Handle concurrent duplicate submission race condition
            existing = self.repository.get_by_idempotency_key(idempotency_key)
            if existing is not None:
                return existing, False
            raise

    def get_job(self, job_id: UUID) -> Job:
        """Fetch a job by ID or raise JobNotFoundError."""
        job = self.repository.get_by_id(job_id)
        if job is None:
            raise JobNotFoundError(f"Job {job_id} not found")
        return job

    def list_jobs(self, status: Optional[JobStatus] = None) -> list[Job]:
        """List all jobs, optionally filtered by status."""
        return self.repository.list_jobs(status=status)

    def get_dead_letter_jobs(self) -> list[Job]:
        """Return all permanently failed (dead-letter) jobs."""
        return self.repository.get_dead_letter_jobs()

    def retry_job(self, job_id: UUID) -> Job:
        """Retry a failed job; raises JobNotFoundError or InvalidStateTransitionError."""
        job = self.get_job(job_id)
        return self.repository.retry_failed_job(job.id)

    def get_report_file_path(self, job_id: UUID) -> Path:
        """
        Validate that the job is completed and its result_path is safely
        inside the configured reports directory before returning the Path.
        """
        job = self.get_job(job_id)
        if job.status != JobStatus.COMPLETED or not job.result_path:
            raise JobNotCompletedError(
                f"Job {job_id} is not completed (current status: {job.status.value})"
            )

        reports_root = get_reports_dir().resolve()
        candidate = Path(job.result_path).resolve()

        try:
            candidate.relative_to(reports_root)
        except ValueError as exc:
            raise UnsafeReportPathError("Invalid report file path") from exc

        if not candidate.is_file():
            raise JobNotFoundError(f"Report file for job {job_id} not found")

        return candidate
