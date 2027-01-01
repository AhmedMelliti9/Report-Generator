"""Background worker loop for processing report generation jobs."""

import logging
import threading
import time
from typing import Optional

from app.models.job import InvalidStateTransitionError, JobStatus
from app.repositories.job_repository import JobRepository
from app.services import report_generator

logger = logging.getLogger(__name__)


def process_one_job(repository: Optional[JobRepository] = None) -> bool:
    """
    Claim and process a single pending job.
    Returns True if a job was claimed and processed, False if none were pending.
    """
    repo = repository or JobRepository()
    job = repo.claim_pending_job()
    if job is None:
        return False

    logger.info("Processing job %s: %s (%s)", job.id, job.report_type.value, job.week_start_date)

    try:
        result_path = report_generator.generate_report(job.report_type, job.week_start_date)
        latest = repo.get_by_id(job.id)
        if latest is not None and latest.status == JobStatus.CANCELLED:
            logger.info("Job %s was cancelled during processing; skipping completion", job.id)
            return True
        repo.mark_completed(job.id, result_path)
        logger.info("Job %s completed: %s", job.id, result_path)
    except InvalidStateTransitionError as exc:
        logger.info("Job %s state transition skipped: %s", job.id, exc)
    except Exception as exc:
        logger.error("Job %s failed: %s", job.id, exc)
        latest = repo.get_by_id(job.id)
        if latest is not None and latest.status == JobStatus.CANCELLED:
            logger.info("Job %s was cancelled during processing; skipping failure/retry", job.id)
            return True
        repo.mark_failed(job.id, str(exc))
        repo.increment_retry(job.id)

    return True


def check_stalled_jobs(
    repository: Optional[JobRepository] = None,
    threshold_minutes: int = 10,
    reason: str = "Job stalled: exceeded processing timeout",
) -> int:
    """Mark any stalled processing jobs as failed and trigger retry/dead-letter."""
    repo = repository or JobRepository()
    stalled = repo.get_stalled_jobs(threshold_minutes=threshold_minutes)
    for stalled_job in stalled:
        logger.warning("Marking stalled job %s as failed (%s)", stalled_job.id, reason)
        repo.mark_failed(stalled_job.id, reason)
        repo.increment_retry(stalled_job.id)
    return len(stalled)


def recover_stalled_jobs_on_startup(repository: Optional[JobRepository] = None) -> int:
    """Recover any jobs left in 'processing' state from a previous worker run."""
    return check_stalled_jobs(
        repository=repository,
        threshold_minutes=0,
        reason="Job stalled: worker restarted while processing",
    )


def run_worker(
    stop_event: Optional[threading.Event] = None,
    poll_interval: float = 2.0,
) -> None:
    """Continuously poll PostgreSQL for pending jobs and process them."""
    repo = JobRepository()
    logger.info("Background worker started")

    try:
        recovered = recover_stalled_jobs_on_startup(repo)
        if recovered:
            logger.warning("Recovered %d stalled job(s) on worker startup", recovered)
    except Exception as exc:
        logger.error("Startup stall recovery failed (will continue): %s", exc)

    while not (stop_event is not None and stop_event.is_set()):
        try:
            processed = process_one_job(repo)
            check_stalled_jobs(repo, threshold_minutes=10)
            if not processed:
                time.sleep(poll_interval)
        except Exception as exc:
            logger.error("Worker loop error (will retry): %s", exc)
            time.sleep(poll_interval)
