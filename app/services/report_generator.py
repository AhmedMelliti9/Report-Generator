"""Simulated report generator service."""

import os
import random
import time
from datetime import date, datetime, timezone
from pathlib import Path

from app.models.job import ReportType

DEFAULT_REPORTS_DIR = "/tmp/reports"


class ReportGenerationError(Exception):
    """Raised when simulated report generation fails."""


def get_reports_dir() -> Path:
    """Return the configured directory for generated report files."""
    return Path(os.getenv("REPORTS_DIR", DEFAULT_REPORTS_DIR))


def generate_report(report_type: ReportType | str, week_start_date: date | str) -> str:
    """
    Simulates a long-running report generation.
    Returns the path to the generated report file.
    Raises ReportGenerationError on simulated failures.
    """
    rt = report_type.value if isinstance(report_type, ReportType) else str(report_type)
    week_str = week_start_date.isoformat() if isinstance(week_start_date, date) else str(week_start_date)

    # Simulate 5-15 seconds of work
    time.sleep(random.uniform(5, 15))

    # Simulate random failures (20% chance)
    if random.random() < 0.2:
        raise ReportGenerationError(f"Simulated failure for {rt}")

    # Write a placeholder result file
    reports_dir = get_reports_dir()
    reports_dir.mkdir(parents=True, exist_ok=True)
    result_path = reports_dir / f"{rt}_{week_str}.txt"
    with open(result_path, "w", encoding="utf-8") as f:
        f.write(
            f"Report: {rt}\n"
            f"Week: {week_str}\n"
            f"Generated at: {datetime.now(timezone.utc).isoformat()}\n"
        )

    return str(result_path)
