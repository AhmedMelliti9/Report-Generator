"""Unit and integration tests for job repository, state machine, report generator, and API routes."""

from datetime import date
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.models.job import InvalidStateTransitionError, JobStatus, ReportType
from app.repositories.job_repository import JobRepository
from app.services.job_service import make_idempotency_key
from app.services.report_generator import ReportGenerationError, generate_report
from app.worker.worker import process_one_job


def test_make_idempotency_key_is_deterministic() -> None:
    """Same inputs always produce the same deterministic idempotency key."""
    key1 = make_idempotency_key("weekly_sales", "2024-01-08")
    key2 = make_idempotency_key("weekly_sales", "2024-01-08")
    assert key1 == "weekly_sales:2024-01-08"
    assert key1 == key2


def test_submit_job_returns_202_with_job_id(client: TestClient) -> None:
    """Submitting a new report job returns HTTP 202 with UUID job ID and pending status."""
    res = client.post(
        "/reports",
        json={"report_type": "weekly_sales", "week_start_date": "2024-01-08"},
    )
    assert res.status_code == 202
    data = res.json()
    assert "id" in data
    assert data["status"] == "pending"
    assert data["report_type"] == "weekly_sales"
    assert data["idempotency_key"] == "weekly_sales:2024-01-08"


def test_duplicate_submission_returns_existing_job(
    client: TestClient,
    repository: JobRepository,
) -> None:
    """Submitting the same report type and week twice creates only one job."""
    payload = {"report_type": "weekly_sales", "week_start_date": "2024-01-08"}

    first_res = client.post("/reports", json=payload)
    assert first_res.status_code == 202
    first_job_id = first_res.json()["id"]

    second_res = client.post("/reports", json=payload)
    assert second_res.status_code == 200
    assert second_res.json()["id"] == first_job_id

    all_jobs = repository.list_jobs()
    assert len(all_jobs) == 1


def test_get_job_status_and_list_filter(client: TestClient) -> None:
    """GET /reports/{job_id} returns current state and GET /reports supports status filter."""
    create_res = client.post(
        "/reports",
        json={"report_type": "inventory_summary", "week_start_date": "2024-01-15"},
    )
    assert create_res.status_code == 202
    job_id = create_res.json()["id"]

    status_res = client.get(f"/reports/{job_id}")
    assert status_res.status_code == 200
    assert status_res.json()["status"] == "pending"

    list_pending = client.get("/reports?status=pending")
    assert list_pending.status_code == 200
    assert len(list_pending.json()) == 1

    list_completed = client.get("/reports?status=completed")
    assert list_completed.status_code == 200
    assert list_completed.json() == []


def test_api_validation_and_error_statuses(client: TestClient) -> None:
    """API returns 422 for invalid inputs and 404 for unknown job IDs."""
    bad_type = client.post(
        "/reports",
        json={"report_type": "unknown_report", "week_start_date": "2024-01-08"},
    )
    assert bad_type.status_code == 422

    bad_date = client.post(
        "/reports",
        json={"report_type": "weekly_sales", "week_start_date": "not-a-date"},
    )
    assert bad_date.status_code == 422

    missing_id = uuid4()
    assert client.get(f"/reports/{missing_id}").status_code == 404
    assert client.get(f"/reports/{missing_id}/download").status_code == 404
    assert client.post(f"/reports/{missing_id}/retry").status_code == 404


def test_full_job_lifecycle_and_download(
    client: TestClient,
    repository: JobRepository,
    tmp_path: Path,
) -> None:
    """Full lifecycle: submit -> pending -> processing -> completed -> download."""
    submit_res = client.post(
        "/reports",
        json={"report_type": "customer_behavior", "week_start_date": "2024-01-22"},
    )
    assert submit_res.status_code == 202
    job_id = submit_res.json()["id"]

    # Non-completed job cannot be downloaded
    assert client.get(f"/reports/{job_id}/download").status_code == 400

    report_file = tmp_path / "customer_behavior_2024-01-22.txt"
    report_file.write_text("Report: customer_behavior\n", encoding="utf-8")

    with patch.dict("os.environ", {"REPORTS_DIR": str(tmp_path)}):
        with patch("app.services.report_generator.generate_report", return_value=str(report_file)):
            assert process_one_job(repository) is True

        status_res = client.get(f"/reports/{job_id}")
        assert status_res.status_code == 200
        assert status_res.json()["status"] == "completed"

        dl_res = client.get(f"/reports/{job_id}/download")
        assert dl_res.status_code == 200
        assert "Report: customer_behavior" in dl_res.text


def test_download_rejects_path_traversal(
    client: TestClient,
    repository: JobRepository,
    tmp_path: Path,
) -> None:
    """Download rejects result_path outside the configured reports directory."""
    job = repository.create(ReportType.WEEKLY_SALES, date(2024, 2, 5), "weekly_sales:2024-02-05")
    repository.claim_pending_job()
    repository.mark_completed(job.id, "/etc/passwd")

    with patch.dict("os.environ", {"REPORTS_DIR": str(tmp_path)}):
        res = client.get(f"/reports/{job.id}/download")
        assert res.status_code == 400


def test_invalid_state_transitions_rejected(
    client: TestClient,
    repository: JobRepository,
) -> None:
    """Invalid state transitions (completed->failed, processing->pending, retry completed/dead) are rejected."""
    job = repository.create(ReportType.WEEKLY_SALES, date(2024, 2, 12), "weekly_sales:2024-02-12")
    repository.claim_pending_job()

    # processing -> pending is invalid
    with pytest.raises(InvalidStateTransitionError):
        repository.retry_failed_job(job.id)

    repository.mark_completed(job.id, "/tmp/reports/ok.txt")

    # completed -> failed is invalid
    with pytest.raises(InvalidStateTransitionError):
        repository.mark_failed(job.id, "cannot fail completed")

    # Retry completed job via API -> 400
    retry_res = client.post(f"/reports/{job.id}/retry")
    assert retry_res.status_code == 400


def test_manual_retry_on_failed_job(
    client: TestClient,
    repository: JobRepository,
) -> None:
    """A job in failed state with remaining retries can be retried via API."""
    job = repository.create(ReportType.WEEKLY_SALES, date(2024, 2, 19), "weekly_sales:2024-02-19")
    repository.claim_pending_job()
    repository.mark_failed(job.id, "transient error")

    res = client.post(f"/reports/{job.id}/retry")
    assert res.status_code == 200
    assert res.json()["status"] == "pending"


def test_report_generator_success_and_failure(tmp_path: Path) -> None:
    """Unit test report_generator for both success and simulated failure."""
    with patch.dict("os.environ", {"REPORTS_DIR": str(tmp_path)}):
        with patch("app.services.report_generator.time.sleep"), patch(
            "app.services.report_generator.random.random", return_value=0.9
        ):
            path = generate_report("weekly_sales", "2024-01-08")
            assert Path(path).is_file()
            assert "Report: weekly_sales" in Path(path).read_text(encoding="utf-8")

        with patch("app.services.report_generator.time.sleep"), patch(
            "app.services.report_generator.random.random", return_value=0.1
        ):
            with pytest.raises(ReportGenerationError):
                generate_report("weekly_sales", "2024-01-08")


def test_react_ui_served_at_root(client: TestClient) -> None:
    """GET / serves the React job dashboard HTML."""
    res = client.get("/")
    assert res.status_code == 200
    assert "Report Generator" in res.text
    assert "ReactDOM" in res.text


def test_cancel_job_endpoint_and_invalid_cancellations(
    client: TestClient,
    repository: JobRepository,
) -> None:
    """Pending jobs can be cancelled; completed/cancelled jobs cannot be cancelled or retried."""
    create_res = client.post(
        "/reports",
        json={"report_type": "weekly_sales", "week_start_date": "2024-04-01"},
    )
    assert create_res.status_code == 202
    job_id = create_res.json()["id"]

    cancel_res = client.post(f"/reports/{job_id}/cancel")
    assert cancel_res.status_code == 200
    assert cancel_res.json()["status"] == "cancelled"

    # Cannot cancel again or retry a cancelled job
    assert client.post(f"/reports/{job_id}/cancel").status_code == 400
    assert client.post(f"/reports/{job_id}/retry").status_code == 400

    # Completed job cannot be cancelled
    comp_job = repository.create(
        ReportType.INVENTORY_SUMMARY,
        date(2024, 4, 8),
        "inventory_summary:2024-04-08",
    )
    repository.claim_pending_job()
    repository.mark_completed(comp_job.id, "/tmp/reports/ok.txt")
    assert client.post(f"/reports/{comp_job.id}/cancel").status_code == 400


def test_estimated_completion_time_uses_average_duration(
    client: TestClient,
    repository: JobRepository,
) -> None:
    """Pending/processing jobs include estimated_completion_at based on completed job duration."""
    from datetime import datetime, timedelta
    from app.db import db_connection

    done_job = repository.create(
        ReportType.WEEKLY_SALES,
        date(2024, 4, 15),
        "weekly_sales:2024-04-15",
    )
    repository.claim_pending_job()
    repository.mark_completed(done_job.id, "/tmp/reports/done.txt")

    now = datetime.utcnow()
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE jobs SET started_at = %s, completed_at = %s WHERE id = %s;",
                (now - timedelta(seconds=12), now, str(done_job.id)),
            )

    pending_res = client.post(
        "/reports",
        json={"report_type": "weekly_sales", "week_start_date": "2024-04-22"},
    )
    assert pending_res.status_code == 202
    data = pending_res.json()
    assert data["average_processing_seconds"] == pytest.approx(12.0, abs=0.1)
    assert data["estimated_completion_at"] is not None

    done_res = client.get(f"/reports/{done_job.id}")
    assert done_res.status_code == 200
    assert done_res.json()["estimated_completion_at"] is None
