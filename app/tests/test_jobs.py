"""Tests for report job API and idempotency deduplication."""

from fastapi.testclient import TestClient

from app.repositories.job_repository import JobRepository
from app.services.job_service import make_idempotency_key


def test_make_idempotency_key_is_deterministic() -> None:
    """Same inputs always produce the same deterministic idempotency key."""
    key1 = make_idempotency_key("weekly_sales", "2024-01-08")
    key2 = make_idempotency_key("weekly_sales", "2024-01-08")
    assert key1 == "weekly_sales:2024-01-08"
    assert key1 == key2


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
