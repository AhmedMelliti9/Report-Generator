"""Pytest fixtures for Report Generator tests."""

from collections.abc import Iterator
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.db import db_connection
from app.main import app
from app.repositories.job_repository import JobRepository


@pytest.fixture(autouse=True)
def clean_jobs_table() -> Iterator[None]:
    """Ensure a clean jobs table before and after each test."""
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE jobs;")
    yield
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE jobs;")


@pytest.fixture()
def repository() -> JobRepository:
    """Return a JobRepository instance."""
    return JobRepository()


@pytest.fixture()
def client() -> Iterator[TestClient]:
    """Return a FastAPI TestClient with the background worker thread mocked out."""
    with patch("app.main.run_worker"):
        with TestClient(app) as test_client:
            yield test_client
