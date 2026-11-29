"""API request and response models."""

from pydantic import BaseModel, Field, field_validator

from api.db.models import DEFAULT_GENERATION_TIMEOUT_SECONDS


class EvaluationCreateRequest(BaseModel):
    """Request model for creating a new evaluation."""

    api_key_id: str = Field(
        ..., min_length=1, max_length=64, description="ID of your stored LLM API key"
    )
    model: str = Field(..., min_length=1, description="Model name used to execute the evaluation")
    problem_ids: list[str] = Field(..., min_length=1, description="List of problem IDs to evaluate")
    strategy_names: list[str] = Field(
        ..., min_length=1, description="List of strategy names to use"
    )
    budget_cap_usd: float | None = Field(None, ge=0, description="Maximum budget in USD")
    reuse_history: bool = Field(
        False, description="Reuse compatible completed units from your own history"
    )
    enable_quality_analysis: bool = Field(
        False,
        description="Analyze code quality and multi-round evolution; uses extra CPU and sandbox time",
    )
    timeout_seconds: int = Field(
        300,
        ge=1,
        deprecated=True,
        description=(
            "Not supported: omit this field. Explicit values, including null, return HTTP 400. "
            "The legacy schema default 300 is not an execution setting. "
            "The sandbox currently allows 5 seconds per test case."
        ),
    )
    generation_timeout_seconds: int = Field(
        DEFAULT_GENERATION_TIMEOUT_SECONDS,
        ge=1,
        le=300,
        description="Model request timeout in seconds",
    )
    max_concurrency: int = Field(
        5,
        ge=1,
        deprecated=True,
        description=(
            "Not supported: omit this field. Explicit values, including null, return HTTP 400. "
            "The legacy schema default 5 is not an execution setting. "
            "Evaluation units currently execute serially."
        ),
    )

    @field_validator("timeout_seconds", "max_concurrency", mode="before")
    @classmethod
    def _reject_unsupported_execution_options(cls, value: object) -> object:
        # Omitted defaults bypass validation; every explicit value must fail
        # before persistence or task publication, even null or legacy defaults.
        raise ValueError("This execution option is not supported; omit this field")

    @field_validator("strategy_names")
    @classmethod
    def _reject_duplicate_strategy_names(cls, v: list[str]) -> list[str]:
        """拒绝含重复项的 strategy_names（verify I-4）。

        重复值会让 _create_task_units 生成同 (strategy, problem) 的多个单元，
        但幂等键 (evaluation_id, problem_id, strategy_name) 只落 1 行
        EvaluationResult，而 completed_count/spent_usd 却累加多次，造成单元计数
        与实际结果行数不一致的脏聚合。在入口即返回 400（validation_error），
        杜绝下游歧义，且不改变既有合法请求的行为。

        使用 field_validator（而非 model_validator(mode="after")），pydantic 会把错误
        定位到字段本身，全局校验错误处理器的 details 键为 "strategy_names"，
        客户端可按字段定位。
        """
        if len(set(v)) != len(v):
            raise ValueError("strategy_names must not contain duplicates")
        return v

    @field_validator("problem_ids")
    @classmethod
    def _reject_duplicate_problem_ids(cls, v: list[str]) -> list[str]:
        """拒绝含重复项的 problem_ids（verify I-4），原因同上。

        details 键为 "problem_ids"，便于客户端按字段定位。
        """
        if len(set(v)) != len(v):
            raise ValueError("problem_ids must not contain duplicates")
        return v

    class Config:
        json_schema_extra = {
            "example": {
                "problem_ids": ["1", "2", "3"],
                "api_key_id": "your-stored-key-id",
                "model": "gpt-4o-mini",
                "strategy_names": ["vanilla", "chain_of_thought"],
                "budget_cap_usd": 10.0,
            }
        }


class EvaluationVersionCreateRequest(EvaluationCreateRequest):
    dataset_version_id: str = Field(
        min_length=1, max_length=64, description="ID of an owned personal dataset version"
    )


class EvaluationReusePreviewRequest(EvaluationCreateRequest):
    dataset_version_id: str | None = Field(
        None, min_length=1, max_length=64, description="Optional owned personal dataset version"
    )


class EvaluationUpdateRequest(BaseModel):
    """Request model for updating an evaluation (only pending tasks)."""

    budget_cap_usd: float | None = Field(None, ge=0, description="Updated budget cap")
    timeout_seconds: int | None = Field(
        None,
        ge=1,
        deprecated=True,
        description=(
            "Not supported: omit this field. Explicit values, including null, return HTTP 400; "
            "the evaluation and its budget remain unchanged."
        ),
    )

    @field_validator("timeout_seconds", mode="before")
    @classmethod
    def _reject_unsupported_execution_timeout(cls, value: object) -> object:
        raise ValueError("This execution option is not supported; omit this field")


class PaginationParams(BaseModel):
    """Pagination parameters for list endpoints."""

    limit: int = Field(20, ge=1, le=100, description="Number of items per page")
    offset: int = Field(0, ge=0, description="Number of items to skip")


class AsyncTaskCreateRequest(BaseModel):
    """Submit an async task; evaluations must reference an owned pending draft."""

    task_type: str = Field(
        ..., min_length=1, max_length=32, description="Task type (e.g., evaluation, experiment)"
    )
    entity_id: str = Field(..., min_length=1, description="Related entity ID")
    celery_task_name: str = Field(
        ...,
        min_length=1,
        description="Celery task name to execute (e.g., src.tasks.evaluation.run_evaluation_task)",
    )
    celery_task_args: list | None = Field(
        None, description="Positional arguments; evaluation accepts only omitted, [] or [entity_id]"
    )
    celery_task_kwargs: dict | None = Field(
        None, description="Keyword arguments; evaluation accepts only omitted or {}"
    )

    class Config:
        json_schema_extra = {
            "example": {
                "task_type": "evaluation",
                "entity_id": "eval-123",
                "celery_task_name": "src.tasks.evaluation.run_evaluation_task",
                "celery_task_args": ["eval-123"],
                "celery_task_kwargs": {},
            }
        }
