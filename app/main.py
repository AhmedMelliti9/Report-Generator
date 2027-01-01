"""FastAPI application entrypoint."""

import logging
import threading

from fastapi import FastAPI, HTTPException

from app.db import verify_connection
from app.routes.reports import router as reports_router
from app.worker.worker import run_worker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

app = FastAPI(title="Report Generator", version="0.1.0")
app.include_router(reports_router)


@app.on_event("startup")
def start_worker() -> None:
    """Start the background worker thread on application startup."""
    thread = threading.Thread(target=run_worker, daemon=True)
    thread.start()


@app.get("/health")
def health_check() -> dict[str, str]:
    """Check API and database connectivity."""
    try:
        verify_connection()
        return {"status": "ok", "database": "connected"}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable: {exc}") from exc
