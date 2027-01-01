# Report Generator

Background report generation system built with FastAPI, PostgreSQL, and a Python threading worker (no external task queues).

## Setup

1. Copy `.env.example` to `.env`:
   ```bash
   cp .env.example .env
   ```
2. Start PostgreSQL and the FastAPI application:
   ```bash
   docker-compose up --build
   ```
3. Verify health and database connection:
   ```bash
   curl http://localhost:8000/health
   ```
