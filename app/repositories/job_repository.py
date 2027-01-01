"""PostgreSQL repository for report jobs."""

import logging
from datetime import date, datetime, timezone
from typing import Optional
from uuid import UUID

from app.db import db_connection
from app.models.job import (
    InvalidStateTransitionError,
    Job,
    JobPriority,
    JobStatus,
    ReportType,
    validate_transition,
)

logger = logging.getLogger(__name__)


def _log_transition(
    job_id: UUID | str,
    from_status: JobStatus | str | None,
    to_status: JobStatus | str,
    reason: str,
) -> None:
    """Log every job state transition with UTC timestamp and reason (NFR-02)."""
    timestamp = datetime.now(timezone.utc).isoformat()
    from_val = from_status.value if isinstance(from_status, JobStatus) else (from_status or "none")
    to_val = to_status.value if isinstance(to_status, JobStatus) else to_status
    logger.info(
        "Job state transition | timestamp=%s job_id=%s transition=%s->%s reason=%s",
        timestamp,
        job_id,
        from_val,
        to_val,
        reason,
    )


class JobRepository:
    """Repository encapsulating all PostgreSQL persistence for jobs."""

    @staticmethod
    def _row_to_job(row: dict) -> Job:
        return Job.model_validate(row)

    def create(
        self,
        report_type: ReportType | str,
        week_start_date: date | str,
        idempotency_key: str,
        priority: JobPriority | str = JobPriority.NORMAL,
    ) -> Job:
        """Insert a new job in 'pending' state and return it."""
        rt = report_type.value if isinstance(report_type, ReportType) else report_type
        prio = priority.value if isinstance(priority, JobPriority) else priority
        with db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO jobs (idempotency_key, report_type, week_start_date, priority, status)
                    VALUES (%s, %s, %s, %s, 'pending')
                    RETURNING *;
                    """,
                    (idempotency_key, rt, week_start_date, prio),
                )
                row = cur.fetchone()
        job = self._row_to_job(row)
        _log_transition(job.id, None, JobStatus.PENDING, f"Job created (priority={prio})")
        return job

    def get_by_id(self, job_id: UUID | str) -> Optional[Job]:
        """Return a job by its UUID, or None if not found."""
        with db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM jobs WHERE id = %s;", (str(job_id),))
                row = cur.fetchone()
        return self._row_to_job(row) if row else None

    def get_by_idempotency_key(self, key: str) -> Optional[Job]:
        """Return an existing job matching the idempotency key, or None."""
        with db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM jobs WHERE idempotency_key = %s;", (key,))
                row = cur.fetchone()
        return self._row_to_job(row) if row else None

    def list_jobs(self, status: Optional[JobStatus] = None) -> list[Job]:
        """List all jobs, optionally filtered by status, newest first."""
        with db_connection() as conn:
            with conn.cursor() as cur:
                if status is not None:
                    cur.execute(
                        "SELECT * FROM jobs WHERE status = %s ORDER BY created_at DESC;",
                        (status.value,),
                    )
                else:
                    cur.execute("SELECT * FROM jobs ORDER BY created_at DESC;")
                rows = cur.fetchall()
        return [self._row_to_job(row) for row in rows]

    def claim_pending_job(self) -> Optional[Job]:
        """Atomically claim one pending job using FOR UPDATE SKIP LOCKED (highest priority first)."""
        with db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE jobs
                    SET status = 'processing', started_at = NOW(), updated_at = NOW()
                    WHERE id = (
                        SELECT id FROM jobs
                        WHERE status = 'pending'
                        ORDER BY
                            CASE priority
                                WHEN 'high' THEN 0
                                WHEN 'normal' THEN 1
                                WHEN 'low' THEN 2
                                ELSE 3
                            END ASC,
                            created_at ASC
                        FOR UPDATE SKIP LOCKED
                        LIMIT 1
                    )
                    RETURNING *;
                    """
                )
                row = cur.fetchone()
        if not row:
            return None
        job = self._row_to_job(row)
        _log_transition(job.id, JobStatus.PENDING, JobStatus.PROCESSING, "Claimed by worker")
        return job

    def mark_completed(self, job_id: UUID | str, result_path: str) -> Job:
        """Transition a processing job to completed and record result_path."""
        with db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT status FROM jobs WHERE id = %s FOR UPDATE;",
                    (str(job_id),),
                )
                current = cur.fetchone()
                if not current:
                    raise ValueError(f"Job {job_id} not found")
                current_status = JobStatus(current["status"])
                validate_transition(current_status, JobStatus.COMPLETED)

                cur.execute(
                    """
                    UPDATE jobs
                    SET status = 'completed',
                        result_path = %s,
                        completed_at = NOW(),
                        updated_at = NOW()
                    WHERE id = %s
                    RETURNING *;
                    """,
                    (result_path, str(job_id)),
                )
                row = cur.fetchone()
        job = self._row_to_job(row)
        _log_transition(
            job.id,
            current_status,
            JobStatus.COMPLETED,
            f"Report generated at {result_path}",
        )
        return job

    def mark_failed(self, job_id: UUID | str, error_message: str) -> Job:
        """Transition a processing job to failed and store error_message."""
        with db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT status FROM jobs WHERE id = %s FOR UPDATE;",
                    (str(job_id),),
                )
                current = cur.fetchone()
                if not current:
                    raise ValueError(f"Job {job_id} not found")
                current_status = JobStatus(current["status"])
                validate_transition(current_status, JobStatus.FAILED)

                cur.execute(
                    """
                    UPDATE jobs
                    SET status = 'failed',
                        error_message = %s,
                        updated_at = NOW()
                    WHERE id = %s
                    RETURNING *;
                    """,
                    (error_message, str(job_id)),
                )
                row = cur.fetchone()
        job = self._row_to_job(row)
        _log_transition(job.id, current_status, JobStatus.FAILED, error_message)
        return job

    def increment_retry(self, job_id: UUID | str) -> Job:
        """Increment retry_count; return failed job to pending if under max_retries, else dead."""
        with db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT status, retry_count, max_retries FROM jobs WHERE id = %s FOR UPDATE;",
                    (str(job_id),),
                )
                current = cur.fetchone()
                if not current:
                    raise ValueError(f"Job {job_id} not found")

                current_status = JobStatus(current["status"])
                new_retry_count = current["retry_count"] + 1
                max_retries = current["max_retries"]

                if new_retry_count < max_retries:
                    target_status = JobStatus.PENDING
                    reason = f"Retry scheduled ({new_retry_count}/{max_retries})"
                else:
                    target_status = JobStatus.DEAD
                    reason = f"Max retries exceeded ({new_retry_count}/{max_retries})"

                validate_transition(current_status, target_status)

                cur.execute(
                    """
                    UPDATE jobs
                    SET retry_count = %s,
                        status = %s,
                        started_at = CASE WHEN %s = 'pending' THEN NULL ELSE started_at END,
                        updated_at = NOW()
                    WHERE id = %s
                    RETURNING *;
                    """,
                    (new_retry_count, target_status.value, target_status.value, str(job_id)),
                )
                row = cur.fetchone()
        job = self._row_to_job(row)
        _log_transition(job.id, current_status, target_status, reason)
        return job

    def retry_failed_job(self, job_id: UUID | str) -> Job:
        """Manually retry a failed job if retry_count < max_retries."""
        with db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT status, retry_count, max_retries FROM jobs WHERE id = %s FOR UPDATE;",
                    (str(job_id),),
                )
                current = cur.fetchone()
                if not current:
                    raise ValueError(f"Job {job_id} not found")

                current_status = JobStatus(current["status"])
                validate_transition(current_status, JobStatus.PENDING)
                if current["retry_count"] >= current["max_retries"]:
                    raise InvalidStateTransitionError(
                        current_status,
                        JobStatus.PENDING,
                        "retry_count >= max_retries",
                    )

                cur.execute(
                    """
                    UPDATE jobs
                    SET status = 'pending',
                        started_at = NULL,
                        updated_at = NOW()
                    WHERE id = %s
                    RETURNING *;
                    """,
                    (str(job_id),),
                )
                row = cur.fetchone()
        job = self._row_to_job(row)
        _log_transition(job.id, current_status, JobStatus.PENDING, "Manual retry requested")
        return job

    def get_stalled_jobs(self, threshold_minutes: int = 10) -> list[Job]:
        """Return jobs stuck in 'processing' longer than threshold_minutes."""
        with db_connection() as conn:
            with conn.cursor() as cur:
                if threshold_minutes <= 0:
                    cur.execute(
                        """
                        SELECT * FROM jobs
                        WHERE status = 'processing'
                        ORDER BY started_at ASC;
                        """
                    )
                else:
                    cur.execute(
                        """
                        SELECT * FROM jobs
                        WHERE status = 'processing'
                          AND started_at < NOW() - make_interval(mins => %s)
                        ORDER BY started_at ASC;
                        """,
                        (threshold_minutes,),
                    )
                rows = cur.fetchall()
        return [self._row_to_job(row) for row in rows]

    def get_dead_letter_jobs(self) -> list[Job]:
        """Return all jobs in the 'dead' state."""
        return self.list_jobs(status=JobStatus.DEAD)

    def cancel_job(self, job_id: UUID | str) -> Job:
        """Cancel a pending, processing, or failed job."""
        with db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT status FROM jobs WHERE id = %s FOR UPDATE;",
                    (str(job_id),),
                )
                current = cur.fetchone()
                if not current:
                    raise ValueError(f"Job {job_id} not found")

                current_status = JobStatus(current["status"])
                validate_transition(current_status, JobStatus.CANCELLED)

                cur.execute(
                    """
                    UPDATE jobs
                    SET status = 'cancelled',
                        updated_at = NOW()
                    WHERE id = %s
                    RETURNING *;
                    """,
                    (str(job_id),),
                )
                row = cur.fetchone()
        job = self._row_to_job(row)
        _log_transition(job.id, current_status, JobStatus.CANCELLED, "Job cancelled by user")
        return job

    def get_average_processing_seconds(
        self,
        report_type: Optional[ReportType] = None,
    ) -> Optional[float]:
        """Return average processing duration in seconds from completed jobs."""
        with db_connection() as conn:
            with conn.cursor() as cur:
                if report_type is not None:
                    cur.execute(
                        """
                        SELECT AVG(EXTRACT(EPOCH FROM (completed_at - started_at))) AS avg_secs
                        FROM jobs
                        WHERE status = 'completed'
                          AND report_type = %s
                          AND started_at IS NOT NULL
                          AND completed_at IS NOT NULL;
                        """,
                        (report_type.value,),
                    )
                    row = cur.fetchone()
                    if row and row["avg_secs"] is not None:
                        return float(row["avg_secs"])

                cur.execute(
                    """
                    SELECT AVG(EXTRACT(EPOCH FROM (completed_at - started_at))) AS avg_secs
                    FROM jobs
                    WHERE status = 'completed'
                      AND started_at IS NOT NULL
                      AND completed_at IS NOT NULL;
                    """
                )
                row = cur.fetchone()
        if row and row["avg_secs"] is not None:
            return float(row["avg_secs"])
        return None

    def count_jobs_ahead(self, job: Job) -> int:
        """Count active jobs (processing or higher-priority/earlier pending) ahead of `job`."""
        with db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT COUNT(*) AS ahead
                    FROM jobs
                    WHERE id <> %s
                      AND (
                        status = 'processing'
                        OR (
                            status = 'pending'
                            AND (
                                CASE priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 WHEN 'low' THEN 2 ELSE 3 END
                                <
                                CASE %s WHEN 'high' THEN 0 WHEN 'normal' THEN 1 WHEN 'low' THEN 2 ELSE 3 END
                                OR (
                                    priority = %s
                                    AND created_at < %s
                                )
                            )
                        )
                      );
                    """,
                    (str(job.id), job.priority.value, job.priority.value, job.created_at),
                )
                row = cur.fetchone()
        return int(row["ahead"]) if row else 0
