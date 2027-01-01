"""Tests for background worker processing, retries, dead-lettering, and stall recovery."""

from datetime import date, datetime, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.db import db_connection
from app.models.job import JobPriority, JobStatus, ReportType
from app.repositories.job_repository import JobRepository
from app.services.report_generator import ReportGenerationError
from app.worker.worker import (
    check_stalled_jobs,
    process_one_job,
    recover_stalled_jobs_on_startup,
)


def test_worker_processes_pending_job_to_completed(repository: JobRepository) -> None:
    """Worker claims a pending job and marks it completed when generation succeeds."""
    job = repository.create(
        ReportType.WEEKLY_SALES,
        date(2024, 1, 8),
        "weekly_sales:2024-01-08",
    )

    with patch("app.services.report_generator.generate_report", return_value="/tmp/reports/test.txt"):
        assert process_one_job(repository) is True

    updated = repository.get_by_id(job.id)
    assert updated is not None
    assert updated.status == JobStatus.COMPLETED
    assert updated.result_path == "/tmp/reports/test.txt"


def test_worker_returns_false_when_no_pending_jobs(repository: JobRepository) -> None:
    """Worker returns False when queue is empty."""
    assert process_one_job(repository) is False


def test_worker_failure_increments_retry_and_requeues(repository: JobRepository) -> None:
    """On failure under max_retries, retry_count increments and job returns to pending."""
    job = repository.create(
        ReportType.INVENTORY_SUMMARY,
        date(2024, 1, 8),
        "inventory_summary:2024-01-08",
    )

    with patch(
        "app.services.report_generator.generate_report",
        side_effect=ReportGenerationError("Simulated failure"),
    ):
        assert process_one_job(repository) is True

    updated = repository.get_by_id(job.id)
    assert updated is not None
    assert updated.retry_count == 1
    assert updated.status == JobStatus.PENDING
    assert updated.error_message == "Simulated failure"


def test_worker_moves_job_to_dead_after_max_retries(
    client: TestClient,
    repository: JobRepository,
) -> None:
    """Job failing 3 times transitions to dead and appears in dead-letter endpoint."""
    job = repository.create(
        ReportType.CUSTOMER_BEHAVIOR,
        date(2024, 1, 8),
        "customer_behavior:2024-01-08",
    )

    with patch(
        "app.services.report_generator.generate_report",
        side_effect=ReportGenerationError("Persistent failure"),
    ):
        for _ in range(3):
            assert process_one_job(repository) is True

    updated = repository.get_by_id(job.id)
    assert updated is not None
    assert updated.status == JobStatus.DEAD
    assert updated.retry_count == 3

    dl_res = client.get("/reports/dead-letter")
    assert dl_res.status_code == 200
    assert [item["id"] for item in dl_res.json()] == [str(job.id)]

    # Retrying a dead job must be rejected with 400
    retry_res = client.post(f"/reports/{job.id}/retry")
    assert retry_res.status_code == 400


def test_stalled_job_detected_and_marked_failed(repository: JobRepository) -> None:
    """A job stuck in processing > 10 minutes is detected, failed, and retried."""
    job = repository.create(
        ReportType.WEEKLY_SALES,
        date(2024, 3, 4),
        "weekly_sales:2024-03-04",
    )
    repository.claim_pending_job()

    stale_started_at = datetime.utcnow() - timedelta(minutes=11)
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE jobs SET started_at = %s WHERE id = %s;",
                (stale_started_at, str(job.id)),
            )

    stalled_count = check_stalled_jobs(repository, threshold_minutes=10)
    assert stalled_count == 1

    updated = repository.get_by_id(job.id)
    assert updated is not None
    assert updated.status == JobStatus.PENDING
    assert updated.retry_count == 1
    assert updated.error_message == "Job stalled: exceeded processing timeout"


def test_startup_recovery_recovers_processing_jobs(repository: JobRepository) -> None:
    """Jobs left in processing state from a prior crash are recovered on worker startup."""
    job = repository.create(
        ReportType.INVENTORY_SUMMARY,
        date(2024, 3, 11),
        "inventory_summary:2024-03-11",
    )
    repository.claim_pending_job()

    recovered = recover_stalled_jobs_on_startup(repository)
    assert recovered == 1

    updated = repository.get_by_id(job.id)
    assert updated is not None
    assert updated.status == JobStatus.PENDING
    assert updated.retry_count == 1
    assert updated.error_message == "Job stalled: worker restarted while processing"


def test_high_priority_jobs_claimed_before_low_priority(repository: JobRepository) -> None:
    """Worker claims high-priority jobs before normal and low-priority jobs."""
    low_job = repository.create(
        ReportType.WEEKLY_SALES,
        date(2024, 5, 6),
        "weekly_sales:2024-05-06",
        priority=JobPriority.LOW,
    )
    normal_job = repository.create(
        ReportType.INVENTORY_SUMMARY,
        date(2024, 5, 6),
        "inventory_summary:2024-05-06",
        priority=JobPriority.NORMAL,
    )
    high_job = repository.create(
        ReportType.CUSTOMER_BEHAVIOR,
        date(2024, 5, 6),
        "customer_behavior:2024-05-06",
        priority=JobPriority.HIGH,
    )

    first = repository.claim_pending_job()
    second = repository.claim_pending_job()
    third = repository.claim_pending_job()

    assert first is not None and first.id == high_job.id
    assert second is not None and second.id == normal_job.id
    assert third is not None and third.id == low_job.id


def test_cancelled_job_not_overwritten_by_worker(repository: JobRepository) -> None:
    """If a job is cancelled while processing, worker preserves cancelled status."""
    job = repository.create(
        ReportType.WEEKLY_SALES,
        date(2024, 5, 13),
        "weekly_sales:2024-05-13",
    )

    def cancel_mid_run(*args, **kwargs) -> str:
        repository.cancel_job(job.id)
        return "/tmp/reports/cancelled.txt"

    with patch("app.services.report_generator.generate_report", side_effect=cancel_mid_run):
        assert process_one_job(repository) is True

    updated = repository.get_by_id(job.id)
    assert updated is not None
    assert updated.status == JobStatus.CANCELLED
