# Report Generator

An asynchronous background report generation system built with **FastAPI**, **PostgreSQL**, a **Python threading worker**, and a **React dashboard**. All job state, queuing, deduplication, priority scheduling, retries, and failure recovery are backed directly by PostgreSQL without external task queue brokers.

---

## Features

- **Non-blocking Job Submission (`202 Accepted`)**: Clients submit report requests and immediately receive a UUID job ID while generation runs asynchronously in the background.
- **Deterministic Idempotency Deduplication**: Duplicate requests for the same `report_type` and `week_start_date` (`<report_type>:<week_start_date>`) return the existing job (`200 OK`) instead of creating duplicates.
- **Atomic Priority Queueing (`FOR UPDATE SKIP LOCKED`)**: Supports `high`, `normal`, and `low` priorities, claiming highest-priority jobs first without race conditions.
- **Automatic Retries & Dead-Letter Queue**: Failed jobs are retried up to `max_retries` (default `3`) before moving to `dead` status, accessible via `GET /reports/dead-letter`.
- **Stalled Job Detection & Startup Recovery**: Jobs stuck in `processing` beyond 10 minutes—or left in `processing` after a worker crash/restart—are automatically marked `failed` and requeued or dead-lettered.
- **Job Cancellation**: Active (`pending`, `processing`, `failed`) jobs can be cancelled via `POST /reports/{job_id}/cancel`; cancelled jobs are not overwritten by in-flight workers.
- **Estimated Completion Time (ETA)**: Computes `estimated_completion_at` for `pending` and `processing` jobs using historical average processing duration from completed jobs.
- **Live React Dashboard**: Served at `/` (`http://localhost:8000/`), polling `GET /reports` every 2 seconds with status filtering, priority submission, ETA display, and download/retry/cancel actions.
- **Path Traversal Protection**: Report downloads validate that resolved file paths remain strictly inside the configured `REPORTS_DIR`.

---

## Architecture

```text
Client / React UI (/)
        │
        ▼
  FastAPI API (/reports)
        │
        ▼
  PostgreSQL (jobs table)  ◄── Atomic claim (FOR UPDATE SKIP LOCKED)
        ▲
        │
  Background Worker Thread (daemon)
        │
        ▼
  Report Generator -> REPORTS_DIR (/tmp/reports)
```

### Job State Machine

```text
PENDING ──► PROCESSING ──► COMPLETED
   ▲            │
   │            ├──► FAILED ──► (retry_count < max_retries) ──► PENDING
   │            │       │
   │            │       └──► (retry_count >= max_retries) ───► DEAD
   │            │
   └────────────┴──► CANCELLED
```

---

## API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | React job dashboard |
| `GET` | `/health` | API & PostgreSQL health check |
| `POST` | `/reports` | Submit a report job (`202` new, `200` duplicate) |
| `GET` | `/reports` | List all jobs (optional `?status=` filter) |
| `GET` | `/reports/dead-letter` | List permanently failed (`dead`) jobs |
| `GET` | `/reports/{job_id}` | Get job status, metadata, and ETA |
| `GET` | `/reports/{job_id}/download` | Download completed report (`400` if not completed) |
| `POST` | `/reports/{job_id}/retry` | Retry a `failed` job (`400` for other states) |
| `POST` | `/reports/{job_id}/cancel` | Cancel a `pending`, `processing`, or `failed` job |

### Supported Report Types
- `weekly_sales`
- `inventory_summary`
- `customer_behavior`

### Supported Priorities
- `high`, `normal` (default), `low`

---

## Quick Start

### 1. Configure Environment

```bash
cp .env.example .env
```

### 2. Start with Docker Compose

```bash
docker-compose up --build
```

- **React Dashboard**: http://localhost:8000/
- **OpenAPI Docs**: http://localhost:8000/docs
- **Health Check**: http://localhost:8000/health

### 3. Run the Test Suite

```bash
docker-compose exec app pytest -v
```

---

## Project Structure

```text
├── docker-compose.yml
├── Dockerfile
├── requirements.txt
├── .env.example
├── migrations/
│   ├── 001_create_jobs.sql
│   └── 002_add_priority.sql
└── app/
    ├── main.py                        # FastAPI app, startup migrations, worker thread & UI route
    ├── db.py                          # PostgreSQL connection pool & retry helper
    ├── models/job.py                  # Enums, Pydantic schemas, state machine rules
    ├── repositories/job_repository.py # SQL persistence & FOR UPDATE SKIP LOCKED claim
    ├── services/
    │   ├── job_service.py             # Idempotency, ETA calculation, download validation
    │   └── report_generator.py        # Simulated report generation
    ├── worker/worker.py               # Background polling loop & stall recovery
    ├── routes/reports.py              # REST API routes
    ├── static/index.html              # React dashboard
    └── tests/
        ├── conftest.py
        ├── test_jobs.py
        └── test_worker.py
```
