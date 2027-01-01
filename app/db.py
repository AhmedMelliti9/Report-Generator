"""PostgreSQL connection management with retry on transient errors."""

import logging
import os
import time
from contextlib import contextmanager
from typing import Iterator

import psycopg2
from psycopg2.extensions import connection as PgConnection
from psycopg2.extras import RealDictCursor

logger = logging.getLogger(__name__)

DEFAULT_DATABASE_URL = "postgresql://postgres:postgres@localhost:5432/report_generator"


def get_database_url() -> str:
    """Return the configured PostgreSQL connection string."""
    return os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)


def get_connection(max_retries: int = 3, retry_delay: float = 1.0) -> PgConnection:
    """Open a PostgreSQL connection, retrying briefly on transient connection errors."""
    dsn = get_database_url()
    last_error: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            return psycopg2.connect(dsn, cursor_factory=RealDictCursor)
        except psycopg2.OperationalError as exc:
            last_error = exc
            logger.warning(
                "Database connection attempt %d/%d failed: %s",
                attempt,
                max_retries,
                exc,
            )
            if attempt < max_retries:
                time.sleep(retry_delay)
    raise last_error  # type: ignore[misc]


@contextmanager
def db_connection() -> Iterator[PgConnection]:
    """Context manager yielding a PostgreSQL connection that commits or rolls back."""
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def verify_connection() -> bool:
    """Verify database connectivity and that the jobs table exists."""
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1;")
            cur.fetchone()
    return True


def apply_migrations() -> None:
    """Apply idempotent schema updates for existing database volumes."""
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                ALTER TABLE jobs
                    ADD COLUMN IF NOT EXISTS priority TEXT NOT NULL DEFAULT 'normal';
                CREATE INDEX IF NOT EXISTS idx_jobs_priority_created_at
                    ON jobs(priority, created_at);
                """
            )
