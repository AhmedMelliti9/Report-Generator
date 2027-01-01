"""FastAPI application entrypoint."""

from fastapi import FastAPI, HTTPException

from app.db import verify_connection

app = FastAPI(title="Report Generator", version="0.1.0")


@app.get("/health")
def health_check() -> dict[str, str]:
    """Check API and database connectivity."""
    try:
        verify_connection()
        return {"status": "ok", "database": "connected"}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable: {exc}") from exc
