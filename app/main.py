"""FastAPI application entrypoint."""

import logging
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

from app.db import apply_migrations, verify_connection
from app.routes.reports import router as reports_router
from app.worker.worker import run_worker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

app = FastAPI(title="Report Generator", version="0.1.0")
app.include_router(reports_router)

STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


@app.on_event("startup")
def start_worker() -> None:
    """Ensure schema migrations are applied and start the background worker thread."""
    try:
        apply_migrations()
    except Exception as exc:
        logging.getLogger(__name__).warning("Migration check on startup failed: %s", exc)
    thread = threading.Thread(target=run_worker, daemon=True)
    thread.start()


@app.get("/", include_in_schema=False)
def serve_ui() -> FileResponse:
    """Serve the React job dashboard."""
    return FileResponse(STATIC_INDEX)


@app.get("/health")
def health_check() -> dict[str, str]:
    """Check API and database connectivity."""
    try:
        verify_connection()
        return {"status": "ok", "database": "connected"}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable: {exc}") from exc
