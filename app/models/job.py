"""Job domain models, enums, and state machine validation."""

from datetime import date, datetime
from enum import Enum
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ReportType(str, Enum):
    """Supported report types (FR-02)."""

    WEEKLY_SALES = "weekly_sales"
    INVENTORY_SUMMARY = "inventory_summary"
    CUSTOMER_BEHAVIOR = "customer_behavior"


class JobPriority(str, Enum):
    """Supported job priorities (high processed before normal/low)."""

    HIGH = "high"
    NORMAL = "normal"
    LOW = "low"


class JobStatus(str, Enum):
    """Allowed states in the job state machine (FR-04, FR-10, plus cancellation)."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    DEAD = "dead"
    CANCELLED = "cancelled"


VALID_TRANSITIONS: dict[JobStatus, set[JobStatus]] = {
    JobStatus.PENDING: {JobStatus.PROCESSING, JobStatus.CANCELLED},
    JobStatus.PROCESSING: {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED},
    JobStatus.FAILED: {JobStatus.PENDING, JobStatus.DEAD, JobStatus.CANCELLED},
    JobStatus.COMPLETED: set(),
    JobStatus.DEAD: set(),
    JobStatus.CANCELLED: set(),
}


class InvalidStateTransitionError(ValueError):
    """Raised when an invalid job state transition is attempted."""

    def __init__(self, from_status: JobStatus, to_status: JobStatus, reason: str = "") -> None:
        detail = f" ({reason})" if reason else ""
        super().__init__(
            f"Invalid state transition from '{from_status.value}' to '{to_status.value}'{detail}"
        )
        self.from_status = from_status
        self.to_status = to_status


def validate_transition(from_status: JobStatus, to_status: JobStatus) -> None:
    """Validate that transitioning from `from_status` to `to_status` is allowed."""
    allowed = VALID_TRANSITIONS.get(from_status, set())
    if to_status not in allowed:
        raise InvalidStateTransitionError(from_status, to_status)


class Job(BaseModel):
    """Represents a row in the `jobs` PostgreSQL table."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    idempotency_key: str
    report_type: ReportType
    week_start_date: date
    priority: JobPriority = JobPriority.NORMAL
    status: JobStatus
    retry_count: int = 0
    max_retries: int = 3
    error_message: Optional[str] = None
    result_path: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None


class JobCreateRequest(BaseModel):
    """Request payload for submitting a report generation job."""

    report_type: ReportType
    week_start_date: date
    priority: JobPriority = JobPriority.NORMAL


class JobResponse(BaseModel):
    """API response representation of a report job."""

    id: UUID
    idempotency_key: str
    report_type: ReportType
    week_start_date: date
    priority: JobPriority
    status: JobStatus
    retry_count: int
    max_retries: int
    error_message: Optional[str] = None
    result_path: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    estimated_completion_at: Optional[datetime] = None
    average_processing_seconds: Optional[float] = None

    @classmethod
    def from_job(
        cls,
        job: Job,
        estimated_completion_at: Optional[datetime] = None,
        average_processing_seconds: Optional[float] = None,
    ) -> "JobResponse":
        """Convert a domain Job into an API JobResponse."""
        return cls(
            **job.model_dump(),
            estimated_completion_at=estimated_completion_at,
            average_processing_seconds=average_processing_seconds,
        )
