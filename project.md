# Project 09 — Report Generator

## Problem Statement

A data team at an e-commerce company generates weekly reports: sales summaries, inventory analysis, and customer behavior reports. Each report takes 30–120 seconds to generate because it involves multiple database queries and file creation.

Currently, reports are generated synchronously in an HTTP request. The request times out after 30 seconds, leaving reports in a half-finished state with no way to know what happened.

You will build a report generation system where:

- A client submits a report request and immediately receives a job ID
- The report is generated in the background
- The client polls a status endpoint to check progress
- The client downloads the completed report when ready
- Failed reports can be retried
- Duplicate submissions (same report type for the same week) are detected

---

## Why Background Processing Exists

Some operations are too slow, too resource-intensive, or too unreliable to run inside an HTTP request:

| Reason | Example |
|---|---|
| Takes longer than a request timeout | Generating a large report |
| Requires external API calls that may be slow | Sending emails via third-party service |
| Involves heavy computation | Image processing, video encoding |
| Should be decoupled from the user request | Audit logging, analytics events |
| Needs retry on failure | Webhook delivery |

An HTTP request has a timeout (typically 30–60 seconds). If the operation takes longer, the connection closes and the client has no idea if it succeeded or failed.

Background processing solves this by:
1. Accepting the request immediately (fast response: 202 Accepted)
2. Recording the job
3. Processing it asynchronously
4. Providing a way to check status

---

## Functional Requirements

```
FR-01: Clients submit a report request and receive a job ID immediately (HTTP 202).
FR-02: Each report type has a defined job: "weekly_sales", "inventory_summary", "customer_behavior".
FR-03: Clients poll a status endpoint to check job progress.
FR-04: Jobs have states: pending → processing → completed | failed.
FR-05: Completed jobs make the report available for download.
FR-06: Failed jobs include an error message and can be retried.
FR-07: Submitting the same report type for the same week twice returns the existing job ID (deduplication).
FR-08: A stalled job (stuck in "processing" for more than 10 minutes) is automatically marked as failed.
FR-09: Jobs that fail are retried up to 3 times before being marked as permanently failed.
FR-10: A dead-letter list is maintained for jobs that have exceeded maximum retries.
```

---

## Non-Functional Requirements

```
NFR-01: The HTTP API never blocks longer than 100ms on job submission.
NFR-02: Every job state transition is logged with timestamp and reason.
NFR-03: The worker handles its own crash gracefully — stalled jobs are recovered on restart.
NFR-04: Duplicate detection uses a deterministic idempotency key, not timestamps.
NFR-05: All job state is stored in PostgreSQL — no in-memory state.
```

---

## Technical Requirements

### You must use:

- Python 3.11+
- FastAPI
- PostgreSQL (for job state and results)
- Python threading or `asyncio` for background worker (no external queue)
- Docker Compose (from Project 08)
- Git with feature branches

### You must NOT use:

- Celery, RQ, Dramatiq, or any task queue library
- Redis
- Kafka or RabbitMQ
- Any external job scheduler

### Why no task queue library?

This project teaches you what task queues do — not how to configure one. Building it yourself forces you to understand job state, polling, retry logic, and failure recovery. Once you understand these concepts, Celery or a cloud queue is a configuration decision, not a mystery.

---

## Job State Machine

A job must transition through states in a defined order:

```
PENDING → PROCESSING → COMPLETED
                    ↘ FAILED → (retry) → PENDING
                              → (max retries) → DEAD
```

State transition rules:

| From | To | Trigger | Conditions |
|---|---|---|---|
| PENDING | PROCESSING | Worker picks up job | Job not yet being processed |
| PROCESSING | COMPLETED | Worker finishes | Report successfully generated |
| PROCESSING | FAILED | Worker encounters error | Error stored in job record |
| FAILED | PENDING | Retry requested | retry_count < max_retries |
| FAILED | DEAD | Max retries exceeded | retry_count >= max_retries |

**Invalid transitions** (must be rejected):

- COMPLETED → anything (completed jobs are final)
- DEAD → PENDING (dead jobs require manual intervention)
- PROCESSING → PENDING (a job being processed cannot go back to pending)

---

## Idempotency Key Design

An idempotency key is a deterministic string that uniquely identifies a specific logical request.

For reports:

```python
def make_idempotency_key(report_type: str, week_start_date: str) -> str:
    return f"{report_type}:{week_start_date}"
```

Examples:

```
"weekly_sales:2024-01-08"
"inventory_summary:2024-01-08"
```

If a job already exists for this key:
- Return the existing job ID (HTTP 200 or HTTP 202 with existing job)
- Do NOT create a new job

This makes job submission idempotent: submitting the same request twice has the same effect as submitting it once.

---

## Suggested Project Structure

```
09-background-processing/
├── README.md
├── docker-compose.yml
├── .env.example
├── .gitignore
└── app/
    ├── main.py
    ├── models/
    │   └── job.py
    ├── repositories/
    │   └── job_repository.py
    ├── services/
    │   ├── job_service.py
    │   └── report_generator.py
    ├── worker/
    │   └── worker.py
    ├── routes/
    │   └── reports.py
    └── tests/
        ├── conftest.py
        ├── test_jobs.py
        └── test_worker.py
```

### Why a `worker/` module?

The worker is a separate concern from the API. It runs a loop, picks up pending jobs, processes them, and updates state. It should be independently testable and independently runnable.

---

## Database Schema

```sql
CREATE TABLE jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    idempotency_key TEXT UNIQUE NOT NULL,
    report_type TEXT NOT NULL,
    week_start_date DATE NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    retry_count INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    error_message TEXT,
    result_path TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
    started_at TIMESTAMP,
    completed_at TIMESTAMP
);

CREATE INDEX ON jobs(status);
CREATE INDEX ON jobs(idempotency_key);
CREATE INDEX ON jobs(created_at);
```

---

## Implementation Tasks

### Task 1 — Set Up the Project

Copy the Docker Compose setup from Project 08 and adapt it.

Write the database migration.

Verify the database connects.

Commit: `"chore: initialize background processing project"`

---

### Task 2 — Build the Job Repository

In `repositories/job_repository.py`:

- `create(report_type, week_start_date, idempotency_key)` → inserts a new job
- `get_by_id(id)` → returns a job
- `get_by_idempotency_key(key)` → returns a job if it exists (for deduplication)
- `claim_pending_job()` → atomically claims one pending job, sets status to "processing"
- `mark_completed(id, result_path)` → updates status and timestamps
- `mark_failed(id, error_message)` → updates status and error message
- `increment_retry(id)` → increments retry_count, sets status back to "pending" if under limit, else "dead"
- `get_stalled_jobs(threshold_minutes)` → returns processing jobs older than threshold
- `get_dead_letter_jobs()` → returns all dead jobs

The `claim_pending_job` method is critical. It must be atomic to prevent two workers from claiming the same job:

```sql
UPDATE jobs
SET status = 'processing', started_at = NOW(), updated_at = NOW()
WHERE id = (
    SELECT id FROM jobs
    WHERE status = 'pending'
    ORDER BY created_at ASC
    FOR UPDATE SKIP LOCKED
    LIMIT 1
)
RETURNING *;
```

`FOR UPDATE SKIP LOCKED` is a PostgreSQL mechanism for job queue patterns. Look it up and understand what it does.

Commit: `"feat: implement job repository with atomic claim"`

---

### Task 3 — Build the Report Generator

In `services/report_generator.py`, simulate report generation:

```python
def generate_report(report_type: str, week_start_date: str) -> str:
    """
    Simulates a long-running report generation.
    Returns the path to the generated report file.
    Raises ReportGenerationError on simulated failures.
    """
    import time
    import random

    # Simulate 5-15 seconds of work
    time.sleep(random.uniform(5, 15))

    # Simulate random failures (20% chance)
    if random.random() < 0.2:
        raise ReportGenerationError(f"Simulated failure for {report_type}")

    # Write a placeholder result file
    result_path = f"/tmp/reports/{report_type}_{week_start_date}.txt"
    os.makedirs("/tmp/reports", exist_ok=True)
    with open(result_path, "w") as f:
        f.write(f"Report: {report_type}\nWeek: {week_start_date}\nGenerated at: {datetime.utcnow()}\n")

    return result_path
```

Commit: `"feat: implement simulated report generator"`

---

### Task 4 — Build the Worker

In `worker/worker.py`, implement a worker loop:

```python
def run_worker():
    while True:
        job = repository.claim_pending_job()
        if job is None:
            time.sleep(2)  # No jobs available — wait and poll again
            continue

        logger.info(f"Processing job {job.id}: {job.report_type}")

        try:
            result_path = report_generator.generate_report(job.report_type, job.week_start_date)
            repository.mark_completed(job.id, result_path)
            logger.info(f"Job {job.id} completed")
        except Exception as e:
            logger.error(f"Job {job.id} failed: {e}")
            repository.mark_failed(job.id, str(e))
            repository.increment_retry(job.id)

        # Check for stalled jobs
        stalled = repository.get_stalled_jobs(threshold_minutes=10)
        for stalled_job in stalled:
            logger.warning(f"Marking stalled job {stalled_job.id} as failed")
            repository.mark_failed(stalled_job.id, "Job stalled: exceeded processing timeout")
            repository.increment_retry(stalled_job.id)
```

Start the worker in a background thread when FastAPI starts:

```python
import threading

@app.on_event("startup")
def start_worker():
    thread = threading.Thread(target=run_worker, daemon=True)
    thread.start()
```

Commit: `"feat: implement background worker"`

---

### Task 5 — Build the API Routes

```
POST /reports               → submit a report job (201 if new, 200 if duplicate)
GET  /reports/{job_id}      → get job status
GET  /reports/{job_id}/download → download completed report (404 if not completed)
GET  /reports               → list all jobs (supports status filter)
POST /reports/{job_id}/retry → retry a failed job (400 if job is not in failed state)
GET  /reports/dead-letter   → list dead-letter jobs
```

Commit: `"feat: implement report API routes"`

---

### Task 6 — Duplicate Detection

Before creating a new job:

1. Compute the idempotency key: `f"{report_type}:{week_start_date}"`
2. Query for an existing job with that key
3. If found: return the existing job with HTTP 200
4. If not found: create a new job, return HTTP 201

Write a test that submits the same report twice and verifies:
- Only one job is created
- The second request returns the same job ID

Commit: `"feat: implement idempotency key deduplication"`

---

### Task 7 — Stalled Job Recovery

The worker should periodically check for stalled jobs (jobs stuck in "processing" for more than 10 minutes). This handles the case where the worker crashed mid-job.

On worker startup, check for any jobs left in "processing" state from a previous run — these are stalled and should be marked as failed.

Commit: `"feat: add stalled job detection and recovery"`

---

### Task 8 — Write Tests

Required tests:

- Submit a job → returns 202 with job ID
- Submit same job twice → returns 200 with same job ID (deduplication)
- Get job status → returns current state
- Worker processes pending job → status transitions to completed
- Worker fails processing → status transitions to failed, retry_count incremented
- Job exceeds max retries → status transitions to dead
- Invalid state transitions rejected (e.g., retry a completed job)
- Stalled job detected and marked as failed

Commit: `"test: add job lifecycle and worker tests"`

---

## Error Handling Requirements

### API-level errors

| Scenario | HTTP Status |
|---|---|
| Invalid report_type | 422 |
| Invalid week_start_date format | 422 |
| Job not found | 404 |
| Download requested on non-completed job | 400 |
| Retry requested on completed job | 400 |
| Retry requested on dead job | 400 |

### Worker-level errors

| Scenario | Handling |
|---|---|
| Report generator throws exception | Mark job as failed, log error, increment retry |
| Job exceeds max retries | Mark as dead, add to dead-letter list |
| Worker thread crashes | On restart, check for stalled jobs |
| Database unavailable | Worker logs error and retries connection |

### Dead-letter concept

A dead-letter queue (or list) holds jobs that have failed beyond recovery. This allows:
- Human investigation of persistent failures
- Manual retry with intervention
- Audit trail of what failed and why

Your dead-letter list is the `GET /reports/dead-letter` endpoint plus the database rows with `status = 'dead'`.

---

## Testing Requirements

### Unit tests

- `job_repository`: test all state transitions
- `report_generator`: test success and failure cases
- Idempotency key generation: same inputs always produce same key

### Integration tests

- Full job lifecycle: submit → pending → processing → completed
- Duplicate submission: two requests → one job
- Failure and retry: failed job → retry → attempt 2
- Max retries: job fails 3 times → moves to dead

### Worker tests

Use `unittest.mock.patch` to mock `report_generator.generate_report`:

```python
with patch("services.report_generator.generate_report", return_value="/tmp/test.txt"):
    worker.process_one_job()
    job = repository.get_by_id(job_id)
    assert job.status == "completed"
```

---
github repo to push : 'https://github.com/AhmedMelliti9/Report-Generator.git'

## Git Requirements

Continue feature branches.

Suggested branches:
- `feature/job-schema`
- `feature/job-repository`
- `feature/worker`
- `feature/report-routes`
- `feature/idempotency`
- `feature/stall-recovery`

---

## Security Requirements

**Job ID is not predictable**

Use UUID for job IDs — not sequential integers. Sequential IDs allow clients to guess other users' job IDs.

**Result path validation**

When a client requests a report download, verify the result file path is within the expected directory and that the job actually belongs to the requesting session. Do not allow path traversal.

---



## Stretch Goals

Do NOT implement:
- Celery, Redis, RabbitMQ, or any external queue
- WebSockets for real-time updates
```

---

## Definition of Done

```
[ ] All functional requirements (FR-01 through FR-10) are met
[ ] Job submission returns 202 immediately (does not wait for processing)
[ ] Job state machine transitions are enforced (invalid transitions rejected)
[ ] Duplicate submission returns existing job ID (idempotency)
[ ] Worker retries failed jobs up to 3 times
[ ] Dead-letter list captures permanently failed jobs
[ ] Stalled jobs are detected and recovered on worker restart
[ ] Every state transition is logged with timestamp and context
[ ] Full lifecycle integration tests pass
[ ] Docker Compose starts the full application including worker
[ ] Debugging exercise completed and answers written
```


### Common Mistakes

- Processing long work inside the HTTP handler — it will timeout
- Using timestamps as idempotency keys — two requests in the same millisecond produce the same key but are separate requests
- Not detecting stalled jobs — the queue fills with jobs stuck in "processing" after a crash
- Retrying everything — some failures are permanent and retrying them is wasted work
- Not logging state transitions — debugging a stuck job without logs is nearly impossible

