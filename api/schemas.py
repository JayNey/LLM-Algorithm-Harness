"""Unified API schemas and response wrappers."""

from typing import Generic, TypeVar

from pydantic import BaseModel, Field

from api.db.models import DEFAULT_GENERATION_TIMEOUT_SECONDS

T = TypeVar("T")


class ApiResponse(BaseModel, Generic[T]):
    """Unified API response wrapper."""

    success: bool = Field(..., description="Whether the request was successful")
    data: T | None = Field(None, description="Response data")
    message: str = Field(..., description="Response message")

    class Config:
        json_schema_extra = {
            "example": {
                "success": True,
                "data": {},
                "message": "Operation successful",
            }
        }


class PaginatedData(BaseModel, Generic[T]):
    """Paginated response data."""

    items: list[T] = Field(..., description="List of items")
    total: int = Field(..., ge=0, description="Total number of items")
    limit: int = Field(..., ge=1, description="Number of items per page")
    offset: int = Field(..., ge=0, description="Current offset")
    has_more: bool = Field(..., description="Whether there are more items")

    class Config:
        json_schema_extra = {
            "example": {
                "items": [],
                "total": 100,
                "limit": 20,
                "offset": 0,
                "has_more": True,
            }
        }


class ProgressInfo(BaseModel):
    """Task progress information."""

    current: int = Field(..., ge=0, description="Current progress count")
    total: int = Field(..., ge=0, description="Total count")
    message: str | None = Field(None, description="Progress message")

    # Backwards compatibility fields (deprecated)
    completed: int | None = Field(
        None, ge=0, description="[Deprecated] Number of completed problems"
    )
    percentage: float | None = Field(
        None, ge=0, le=100, description="[Deprecated] Progress percentage"
    )


class ExecutionProgress(BaseModel):
    """按题目与策略执行单元归一化的完成进度。"""

    completed_units: int = Field(..., ge=0)
    total_units: int = Field(..., ge=0)
    percentage: float = Field(..., ge=0, le=100)


class EvaluationResponse(BaseModel):
    """Evaluation task response model."""

    evaluation_id: str = Field(..., description="Unique evaluation ID")
    async_task_id: str | None = Field(None, description="Current owned AsyncTask ID, not Celery ID")
    can_pause: bool = False
    can_resume: bool = False
    can_update: bool = False
    can_delete: bool = False
    created_at: str = Field(..., description="ISO 8601 creation timestamp")
    updated_at: str = Field(..., description="ISO 8601 update timestamp")
    status: str = Field(..., description="Task status: pending|running|completed|failed|cancelled")
    can_start: bool = Field(..., description="Whether this evaluation can be started")
    can_cancel: bool = Field(..., description="Whether this evaluation can be cancelled")
    execution_progress: ExecutionProgress = Field(..., description="Finished execution units")
    strategy_names: list[str] = Field(..., description="Strategies used in this evaluation")
    model: str | None = Field(None, description="Model name used to execute the evaluation")
    generation_timeout_seconds: int = DEFAULT_GENERATION_TIMEOUT_SECONDS
    problem_count: int = Field(..., ge=0, description="Total number of problems")
    reuse_history: bool = False
    enable_quality_analysis: bool = False
    reused_units: int = Field(0, ge=0)
    new_units: int = Field(0, ge=0)
    spent_usd: float = Field(..., ge=0, description="Amount spent so far in USD")
    budget_cap_usd: float | None = Field(None, ge=0, description="Budget limit in USD")
    known_cost_usd: float | None = Field(None, ge=0, description="Known USD subtotal, if available")
    unknown_cost_count: int = Field(0, ge=0, description="Units with incomplete cost")
    budget_status: str = Field("unlimited", description="Status of the evaluation's USD limit")
    error_message: str | None = Field(None, description="Failure or stoppage reason, if any")
    progress: ProgressInfo | None = Field(None, description="Execution progress")


class ExecutionResultResponse(BaseModel):
    """Single problem execution result response model."""

    result_id: str = Field(..., description="Unique result ID")
    problem_id: str = Field(..., description="Problem ID")
    strategy_name: str = Field(..., description="Strategy used")
    status: str = Field(..., description="Result status: pass|fail|error|timeout")
    execution_time_ms: float = Field(..., ge=0, description="Execution time in milliseconds")
    cost_usd: float = Field(..., ge=0, description="Cost in USD")
    output: str | None = Field(None, description="Command output if available")
    error_message: str | None = Field(None, description="Error message if failed")


class HealthCheckResponse(BaseModel):
    """Health check response."""

    status: str = Field(..., description="Service status")
    version: str = Field(..., description="API version")
    service: str = Field(..., description="Service name")


class AsyncTaskResponse(BaseModel):
    """Async task response model."""

    id: str = Field(..., description="Unique task ID")
    task_type: str = Field(..., description="Task type (e.g., evaluation, experiment)")
    entity_id: str = Field(..., description="Related entity ID (e.g., evaluation_id)")
    celery_task_id: str = Field(..., description="Celery task ID for tracking")
    status: str = Field(
        ..., description="Task status: pending|running|paused|completed|failed|cancelled"
    )
    progress: dict | None = Field(None, description="Task progress information")
    error_message: str | None = Field(None, description="Error message if failed")
    created_at: str = Field(..., description="ISO 8601 creation timestamp")
    started_at: str | None = Field(None, description="ISO 8601 start timestamp")
    completed_at: str | None = Field(None, description="ISO 8601 completion timestamp")
    updated_at: str = Field(..., description="ISO 8601 update timestamp")
