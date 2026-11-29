"""Service layer for evaluation task management.

Tasks are persisted in the business database (issue #151): creating a task
inserts a row, every status/progress transition is written back, and state
survives restarts. Startup preserves records with live async tasks owned by
independent workers; only orphaned non-terminal records are marked failed.

Enhanced with async task support (Task 5): create_evaluation now submits Celery
tasks via TaskManager, and get_evaluation aggregates status from AsyncTask.
"""

import uuid
from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime
from typing import Any, TypedDict

from sqlalchemy import Engine, and_, func, or_, select, update
from sqlalchemy.orm import Session, load_only, object_session
from sqlalchemy.sql.elements import ColumnElement

from api.db import Evaluation, make_engine, make_session_factory, run_migrations
from api.db.engine import business_database_url
from api.db.models import AsyncTask, EvaluationResult, utcnow
from api.models import EvaluationCreateRequest, EvaluationUpdateRequest
from api.schemas import EvaluationResponse, ExecutionProgress, ProgressInfo
from api.services.evaluation_reuse import build_plan, new_cost_unknown, reuse_summary
from src.cost_strategy import MISSING_PRICING_BUDGET
from src.task_manager import TaskManager, evaluation_execution

INTERRUPTED_BY_RESTART = "interrupted by service restart"
_LIVE_TASK_STATUSES = ("pending", "running", "paused")


def _live_evaluation_task_filter(owner_id: str, evaluation_ids: list[str]) -> ColumnElement[bool]:
    """Owned activity includes older tasks missing from the current linkage."""
    return and_(
        AsyncTask.user_id == owner_id,
        AsyncTask.task_type == "evaluation",
        AsyncTask.entity_id.in_(evaluation_ids),
        AsyncTask.status.in_(_LIVE_TASK_STATUSES),
    )


def _iso(value: datetime) -> str:
    return value.isoformat() + "Z"


def _compute_percentage(completed_count: int, problem_count: int, num_strategies: int) -> float:
    """按总单元数（题目数 × 策略数）计算进度百分比，稳定落在 [0, 100]。

    ``completed_count`` 是本 change §5.11 定义的单元数（策略 × 题目），而
    ``problem_count`` 只是题目数；旧公式以 problem_count 为分母会在多策略全部
    完成时算出 >100（如 2 策略 × 2 题目 → 200.0），触发 ProgressInfo.percentage
    的 ``le=100`` 校验失败。因此分母必须是总单元数。边界（无题目或无策略）
    保持既有除零语义返回 0；结果再 clamp 到 [0, 100] 兜底。
    """
    total_units = problem_count * num_strategies
    if not total_units:
        return 0
    percentage = completed_count / total_units * 100
    return min(100.0, max(0.0, percentage))


def _execution_progress(evaluation: Evaluation) -> ExecutionProgress:
    """成功和失败均计为完成单元，终态保留实际进度。"""
    total_units = evaluation.problem_count * len(evaluation.strategy_names)
    completed_units = min(total_units, max(0, evaluation.completed_count + evaluation.failed_count))
    return ExecutionProgress(
        completed_units=completed_units,
        total_units=total_units,
        percentage=completed_units / total_units * 100 if total_units else 0.0,
    )


class _OperationCapabilities(TypedDict):
    async_task_id: str | None
    can_pause: bool
    can_resume: bool
    can_update: bool
    can_delete: bool
    can_start: bool
    can_cancel: bool


def _operation_capabilities(
    evaluation: Evaluation,
    async_task: AsyncTask | None = None,
    has_live_task: bool | None = None,
) -> _OperationCapabilities:
    """仅根据持久化状态投影操作能力，不同步 broker，也不替代归属校验。"""
    if async_task is not None and (
        async_task.id != evaluation.async_task_id
        or async_task.entity_id != evaluation.id
        or async_task.task_type != "evaluation"
        or async_task.user_id != evaluation.user_id
    ):
        async_task = None
    live_task = async_task is not None and async_task.status in ("pending", "running", "paused")
    if has_live_task is None:
        session = object_session(evaluation)
        has_live_task = (
            bool(
                session.scalar(
                    select(AsyncTask.id)
                    .where(_live_evaluation_task_filter(evaluation.user_id, [evaluation.id]))
                    .limit(1)
                )
            )
            if session is not None
            else live_task
        )
    return {
        "async_task_id": async_task.id if async_task is not None else None,
        "can_pause": evaluation.status in ("pending", "running")
        and async_task is not None
        and async_task.status == "running",
        "can_resume": evaluation.status == "paused"
        and async_task is not None
        and async_task.status == "paused",
        "can_update": evaluation.status == "pending",
        "can_delete": evaluation.status in ("pending", "completed", "cancelled")
        and not has_live_task,
        "can_start": evaluation.status == "pending" and not live_task,
        "can_cancel": evaluation.status in ("pending", "running", "paused")
        and (live_task or (evaluation.async_task_id is None and evaluation.status == "running")),
    }


class _CostSummary(TypedDict):
    known_cost_usd: float | None
    unknown_cost_count: int
    budget_status: str


def _cost_counts(session: Session, evaluation_ids: list[str]) -> dict[str, tuple[int, bool]]:
    if not evaluation_ids:
        return {}
    counts: dict[str, tuple[int, bool]] = {}
    for evaluation_id, metrics in session.execute(
        select(EvaluationResult.evaluation_id, EvaluationResult.metrics).where(
            EvaluationResult.evaluation_id.in_(evaluation_ids)
        )
    ):
        metrics = metrics or {}
        unknown, known = counts.get(evaluation_id, (0, False))
        missing = new_cost_unknown(metrics)
        counts[evaluation_id] = (
            unknown + int(missing),
            known or bool(metrics.get("cost_known", "cost_usd" in metrics and not missing)),
        )
    return counts


def _cost_summary(evaluation: Evaluation, counts: tuple[int, bool] | None = None) -> _CostSummary:
    if counts is None:
        session = object_session(evaluation)
        counts = _cost_counts(session, [evaluation.id]).get(evaluation.id) if session else None
    unknown, has_known = counts or (0, False)
    cap = evaluation.budget_cap_usd
    missing_pricing = evaluation.error_message == MISSING_PRICING_BUDGET
    if cap is None:
        status = "unlimited"
    elif unknown:
        status = "unknown_cost"
    elif missing_pricing:
        status = "missing_pricing"
    elif evaluation.spent_usd >= cap:
        status = "reached"
    else:
        status = "within_limit"
    return {
        "known_cost_usd": (
            evaluation.spent_usd
            if has_known or evaluation.spent_usd or not (unknown or missing_pricing)
            else None
        ),
        "unknown_cost_count": unknown,
        "budget_status": status,
    }


def _to_response(
    task: Evaluation,
    async_task: AsyncTask | None = None,
    counts: tuple[int, bool] | None = None,
    has_live_task: bool | None = None,
) -> EvaluationResponse:
    """Convert an evaluation row to the API response shape.

    Used for legacy in-memory task execution. For async tasks, use _to_response_async.
    """
    percentage = _compute_percentage(
        task.completed_count, task.problem_count, len(task.strategy_names)
    )
    return EvaluationResponse(
        evaluation_id=task.id,
        created_at=_iso(task.created_at),
        updated_at=_iso(task.updated_at),
        status=task.status,
        **_operation_capabilities(task, async_task, has_live_task),
        execution_progress=_execution_progress(task),
        strategy_names=list(task.strategy_names),
        model=task.model,
        generation_timeout_seconds=task.effective_generation_timeout,
        problem_count=task.problem_count,
        reuse_history=bool(task.reuse_history),
        enable_quality_analysis=bool(task.enable_quality_analysis),
        reused_units=task.reused_units or 0,
        new_units=task.problem_count * len(task.strategy_names) - (task.reused_units or 0),
        spent_usd=task.spent_usd,
        budget_cap_usd=task.budget_cap_usd,
        **_cost_summary(task, counts),
        error_message=task.error_message,
        progress=ProgressInfo(
            current=task.completed_count,
            total=task.problem_count,
            message=None,
            # Backwards compat
            completed=task.completed_count,
            percentage=percentage,
        ),
    )


def _to_response_async(evaluation: Evaluation, async_task: AsyncTask | None) -> EvaluationResponse:
    """Convert Evaluation and AsyncTask to response, aggregating status.

    Used when evaluation has an associated async task. Aggregates:
    - Status from AsyncTask if it's pending/running, else from Evaluation
    - Progress from AsyncTask if available
    - Error message from AsyncTask if available
    """
    status = evaluation.status
    progress = None
    error_message = evaluation.error_message

    if async_task:
        # Use async task status if it's in non-terminal state
        if async_task.status in ("pending", "running", "paused"):
            status = async_task.status

        # Include progress from async task
        if async_task.progress:
            try:
                progress = ProgressInfo(**async_task.progress)
            except Exception:
                # Fallback if progress dict doesn't match schema
                progress = None

        # Prefer async task error message
        if async_task.error_message:
            error_message = async_task.error_message

    # Compute percentage for backwards compatibility (denominator is total units)
    percentage = _compute_percentage(
        evaluation.completed_count, evaluation.problem_count, len(evaluation.strategy_names)
    )

    return EvaluationResponse(
        evaluation_id=evaluation.id,
        created_at=_iso(evaluation.created_at),
        updated_at=_iso(evaluation.updated_at),
        status=status,
        **_operation_capabilities(evaluation, async_task),
        execution_progress=_execution_progress(evaluation),
        strategy_names=list(evaluation.strategy_names),
        model=evaluation.model,
        generation_timeout_seconds=evaluation.effective_generation_timeout,
        problem_count=evaluation.problem_count,
        reuse_history=bool(evaluation.reuse_history),
        enable_quality_analysis=bool(evaluation.enable_quality_analysis),
        reused_units=evaluation.reused_units or 0,
        new_units=evaluation.problem_count * len(evaluation.strategy_names)
        - (evaluation.reused_units or 0),
        spent_usd=evaluation.spent_usd,
        budget_cap_usd=evaluation.budget_cap_usd,
        **_cost_summary(evaluation),
        error_message=error_message,
        progress=progress
        or ProgressInfo(
            current=evaluation.completed_count,
            total=evaluation.problem_count,
            message=None,
            # Backwards compat
            completed=evaluation.completed_count,
            percentage=percentage,
        ),
    )


class EvaluationService:
    """Service for managing evaluation tasks."""

    def __init__(self, database_url: str | None = None):
        """Initialize the service against the business database.

        Runs pending migrations and flags orphaned non-terminal tasks as failed,
        while preserving tasks that independent workers can still execute.
        """
        self._engine = make_engine(database_url or business_database_url())
        run_migrations(self._engine)
        self._session_factory = make_session_factory(self._engine)
        self._recover_interrupted()

    # -- persistence helpers -------------------------------------------------

    @property
    def engine(self) -> Engine:
        """The running service's database engine, available to read-only monitors."""
        return self._engine

    def _session(self) -> Session:
        return self._session_factory()

    def _recover_interrupted(self) -> None:
        """Flag orphaned non-terminal evaluations as failed.

        A live AsyncTask can belong to an independent worker. API startup must
        preserve both queued and running evaluations until that worker finishes.
        """
        with self._session() as session, session.begin():
            owned_tasks = select(AsyncTask.id).where(
                AsyncTask.task_type == "evaluation",
                AsyncTask.entity_id == Evaluation.id,
                AsyncTask.user_id == Evaluation.user_id,
            )
            live_tasks = owned_tasks.where(
                AsyncTask.status.in_(("pending", "running", "paused"))
            ).exists()
            # A pending record without execution evidence is a saved draft.
            # Evaluate evidence and liveness at UPDATE time so a concurrent
            # submission or worker completion cannot be overwritten by startup.
            session.execute(
                update(Evaluation)
                .where(
                    Evaluation.status.in_(("pending", "running")),
                    or_(
                        Evaluation.status == "running",
                        Evaluation.started_at.is_not(None),
                        Evaluation.async_task_id.is_not(None),
                        owned_tasks.exists(),
                    ),
                    ~live_tasks,
                )
                .values(status="failed", error_message=INTERRUPTED_BY_RESTART, updated_at=utcnow())
                .execution_options(synchronize_session=False)
            )

    @staticmethod
    def _is_enqueued(session: Session, evaluation: Evaluation) -> bool:
        """Whether the evaluation has a live AsyncTask a worker can still run."""
        if not evaluation.async_task_id:
            return False
        async_task = session.get(AsyncTask, evaluation.async_task_id)
        return async_task is not None and async_task.status in ("pending", "running", "paused")

    def _owned_task(self, session: Session, evaluation_id: str, owner_id: str) -> Evaluation:
        """Load the task owned by ``owner_id`` or raise the 404-mapped error."""
        task = session.get(Evaluation, evaluation_id)
        if task is None or task.user_id != owner_id:
            raise ValueError(f"Evaluation {evaluation_id} not found")
        return task

    # -- CRUD ----------------------------------------------------------------

    def create_evaluation(
        self,
        request: EvaluationCreateRequest,
        owner_id: str,
        *,
        dataset_version_id: str | None = None,
        auth: Any = None,
    ) -> EvaluationResponse:
        """Create a new evaluation task."""
        task = Evaluation(
            id=str(uuid.uuid4()),
            user_id=owner_id,
            status="pending",
            strategy_names=list(request.strategy_names),
            problem_ids=list(request.problem_ids),
            dataset_version_id=dataset_version_id,
            problem_count=len(request.problem_ids),
            reuse_history=request.reuse_history,
            enable_quality_analysis=request.enable_quality_analysis,
            api_key_id=request.api_key_id,
            model=request.model,
            generation_timeout_seconds=request.generation_timeout_seconds,
            budget_cap_usd=request.budget_cap_usd,
            spent_usd=0.0,
            completed_count=0,
            failed_count=0,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        with self._session() as session, session.begin():
            if request.reuse_history:
                task.reuse_plan = build_plan(task, self._session_factory, auth=auth)
                task.reused_units = reuse_summary(task.reuse_plan)["reused_units"]
            session.add(task)
        return _to_response(task)

    def credential_id(self, evaluation_id: str, owner_id: str) -> str:
        """Return only the owner's credential reference for worker integration."""
        with self._session() as session:
            task = self._owned_task(session, evaluation_id, owner_id)
            return task.api_key_id or ""

    def get_evaluation(self, evaluation_id: str, owner_id: str) -> EvaluationResponse:
        """Get evaluation task details."""
        with self._session() as session:
            task = self._owned_task(session, evaluation_id, owner_id)
            async_task = session.get(AsyncTask, task.async_task_id) if task.async_task_id else None
            return _to_response(task, async_task)

    def list_evaluations(
        self, owner_id: str, status: str | None = None, limit: int = 20, offset: int = 0
    ) -> tuple[list[EvaluationResponse], int]:
        """Count matching evaluations and load only the requested page."""
        with self._session() as session:
            filters = [Evaluation.user_id == owner_id]
            if status:
                filters.append(Evaluation.status == status)
            total = (
                session.scalar(select(func.count()).select_from(Evaluation).where(*filters)) or 0
            )
            page = session.scalars(
                select(Evaluation)
                .where(*filters)
                .options(
                    load_only(
                        Evaluation.id,
                        Evaluation.user_id,
                        Evaluation.status,
                        Evaluation.strategy_names,
                        Evaluation.problem_count,
                        Evaluation.reuse_history,
                        Evaluation.enable_quality_analysis,
                        Evaluation.reused_units,
                        Evaluation.model,
                        Evaluation.generation_timeout_seconds,
                        Evaluation.budget_cap_usd,
                        Evaluation.spent_usd,
                        Evaluation.completed_count,
                        Evaluation.failed_count,
                        Evaluation.error_message,
                        Evaluation.async_task_id,
                        Evaluation.created_at,
                        Evaluation.updated_at,
                        raiseload=True,
                    )
                )
                .order_by(Evaluation.created_at, Evaluation.id)
                .limit(limit)
                .offset(offset)
            ).all()
            task_ids = {task.async_task_id for task in page if task.async_task_id}
            async_tasks = (
                session.scalars(
                    select(AsyncTask)
                    .options(
                        load_only(
                            AsyncTask.id,
                            AsyncTask.user_id,
                            AsyncTask.task_type,
                            AsyncTask.entity_id,
                            AsyncTask.status,
                            raiseload=True,
                        )
                    )
                    .where(
                        or_(
                            AsyncTask.id.in_(task_ids),
                            _live_evaluation_task_filter(owner_id, [task.id for task in page]),
                        )
                    )
                ).all()
                if page
                else []
            )
            linked_tasks = {task.id: task for task in async_tasks}
            live_ids = {
                task.entity_id
                for task in async_tasks
                if task.user_id == owner_id
                and task.task_type == "evaluation"
                and task.status in _LIVE_TASK_STATUSES
            }
            counts = _cost_counts(session, [task.id for task in page])
            responses = [
                _to_response(
                    task,
                    linked_tasks.get(task.async_task_id or ""),
                    counts.get(task.id, (0, False)),
                    task.id in live_ids,
                )
                for task in page
            ]
            return responses, total

    def update_evaluation(
        self, evaluation_id: str, request: EvaluationUpdateRequest, owner_id: str
    ) -> EvaluationResponse:
        """Update evaluation task configuration (pending tasks only)."""
        with self._session() as session, session.begin():
            task = self._owned_task(session, evaluation_id, owner_id)
            if task.status != "pending":
                raise ValueError(f"Cannot update task in {task.status} status")
            if request.budget_cap_usd is not None:
                task.budget_cap_usd = request.budget_cap_usd
            task.updated_at = utcnow()
            async_task = session.get(AsyncTask, task.async_task_id) if task.async_task_id else None
            return _to_response(task, async_task)

    def delete_evaluation(
        self, evaluation_id: str, owner_id: str, cleanup: Callable[[], None] | None = None
    ) -> None:
        """Delete a stopped evaluation, keeping submission fenced through cleanup."""
        self._delete_evaluation(evaluation_id, owner_id, cleanup, remove_task=False)

    def _delete_evaluation(
        self,
        evaluation_id: str,
        owner_id: str,
        cleanup: Callable[[], None] | None,
        *,
        remove_task: bool,
    ) -> None:
        # Exit order commits/closes the DB before releasing execution ownership.
        with ExitStack() as ownership, self._session() as session, session.begin():
            self._owned_task(session, evaluation_id, owner_id)
            manager = TaskManager(session)
            manager._lock_evaluation_admission(owner_id)
            session.expire_all()
            task = self._owned_task(session, evaluation_id, owner_id)
            linked = session.get(AsyncTask, task.async_task_id) if task.async_task_id else None
            if linked is not None:
                manager._lock_business_task(linked)
            # Match worker/artifact lock order: task first, then evaluation.
            session.execute(
                update(Evaluation)
                .where(Evaluation.id == evaluation_id)
                .values(id=Evaluation.id, updated_at=Evaluation.updated_at)
                .execution_options(synchronize_session=False)
            )
            session.refresh(task)
            if task.user_id != owner_id:
                raise ValueError(f"Evaluation {evaluation_id} not found")
            if session.scalar(
                select(AsyncTask.id)
                .where(_live_evaluation_task_filter(owner_id, [evaluation_id]))
                .limit(1)
            ):
                raise ValueError(
                    "Cannot delete active task; cancel it and wait for the worker to stop"
                )
            if task.status not in ("pending", "completed", "cancelled"):
                raise ValueError(f"Cannot delete task in {task.status} status")
            ownership.enter_context(evaluation_execution(evaluation_id))
            if cleanup:
                cleanup()
            session.delete(task)
            if (
                remove_task
                and linked is not None
                and (
                    linked.user_id == owner_id
                    and linked.entity_id == evaluation_id
                    and linked.task_type == "evaluation"
                )
            ):
                session.flush()
                session.delete(linked)

    # -- async task support (Task 5) ----------------------------------------

    def create_evaluation_async(
        self, request: EvaluationCreateRequest, owner_id: str
    ) -> EvaluationResponse:
        """Create evaluation and submit Celery async task.

        This is the new async-aware version that:
        1. Creates an Evaluation record
        2. Creates and submits an AsyncTask via TaskManager
        3. Links them together
        4. Returns response with async task status
        """
        session = self._session()
        try:
            task_manager = TaskManager(session)

            # 1. Create Evaluation record
            evaluation = Evaluation(
                id=str(uuid.uuid4()),
                user_id=owner_id,
                status="pending",
                strategy_names=list(request.strategy_names),
                problem_ids=list(request.problem_ids),
                problem_count=len(request.problem_ids),
                reuse_history=request.reuse_history,
                enable_quality_analysis=request.enable_quality_analysis,
                api_key_id=request.api_key_id,
                model=request.model,
                generation_timeout_seconds=request.generation_timeout_seconds,
                budget_cap_usd=request.budget_cap_usd,
                spent_usd=0.0,
                completed_count=0,
                failed_count=0,
                created_at=utcnow(),
                updated_at=utcnow(),
            )
            if request.reuse_history:
                evaluation.reuse_plan = build_plan(evaluation, self._session_factory)
                evaluation.reused_units = reuse_summary(evaluation.reuse_plan)["reused_units"]
            session.add(evaluation)
            session.flush()

            # 2. Link + enqueue atomically: the AsyncTask and its evaluation
            #    linkage are committed before the Celery message is published,
            #    so the worker always resolves evaluation.async_task_id.
            def link(async_task: AsyncTask) -> None:
                evaluation.async_task_id = async_task.id

            async_task = task_manager.enqueue_task(
                task_type="evaluation",
                entity_id=evaluation.id,
                user_id=owner_id,
                celery_task_name="src.tasks.evaluation.run_evaluation_task",
                celery_task_args=(evaluation.id,),
                on_before_publish=link,
            )

            return _to_response_async(evaluation, async_task)
        finally:
            session.close()

    def get_evaluation_async(self, evaluation_id: str, owner_id: str) -> EvaluationResponse:
        """Get evaluation with aggregated AsyncTask status.

        Returns the evaluation with status aggregated from AsyncTask if present.
        """
        session = self._session()
        try:
            task = self._owned_task(session, evaluation_id, owner_id)

            # Load async task if linked
            async_task = None
            if task.async_task_id:
                async_task = session.get(AsyncTask, task.async_task_id)

            return _to_response_async(task, async_task)
        finally:
            session.close()

    def pause_evaluation(self, evaluation_id: str, owner_id: str) -> EvaluationResponse:
        """Pause a running evaluation task.

        Only pauses if:
        - Evaluation exists and belongs to owner
        - Evaluation has an associated AsyncTask
        - AsyncTask is in running state
        """
        session = self._session()
        try:
            evaluation = self._owned_task(session, evaluation_id, owner_id)

            if not evaluation.async_task_id:
                raise ValueError("Evaluation has no associated task")

            # Load and pause the async task
            task_manager = TaskManager(session)
            async_task = task_manager.pause_task(evaluation.async_task_id, owner_id)

            return _to_response_async(evaluation, async_task)
        finally:
            session.close()

    def resume_evaluation(self, evaluation_id: str, owner_id: str) -> EvaluationResponse:
        """Resume a paused or failed evaluation task.

        Creates a new AsyncTask to resume execution from the checkpoint.
        """
        session = self._session()
        ownership = ExitStack()
        try:
            evaluation = self._owned_task(session, evaluation_id, owner_id)
            ownership.enter_context(evaluation_execution(evaluation_id))
            session.refresh(evaluation)

            if not evaluation.async_task_id:
                raise ValueError("Evaluation has no associated task")

            task_manager = TaskManager(session)

            # Verify old task is in resumable state
            old_task = task_manager.get_task(evaluation.async_task_id, owner_id)
            if old_task.status not in ("paused", "failed"):
                raise ValueError(
                    f"Cannot resume evaluation in status '{old_task.status}'; only 'paused' or 'failed' tasks can resume"
                )

            def link(async_task: AsyncTask) -> None:
                claimed = (
                    session.query(Evaluation)
                    .filter(
                        Evaluation.id == evaluation_id,
                        Evaluation.user_id == owner_id,
                        Evaluation.async_task_id == old_task.id,
                    )
                    .update(
                        {
                            Evaluation.async_task_id: async_task.id,
                            Evaluation.status: "pending",
                            Evaluation.updated_at: utcnow(),
                        },
                        synchronize_session=False,
                    )
                )
                if claimed != 1:
                    session.rollback()
                    raise ValueError("Cannot resume evaluation whose queue linkage has changed")
                session.refresh(evaluation)

            # Reserve quota and commit the new linkage before workers receive
            # the message; otherwise they can resurrect the old paused task.
            new_task = task_manager.enqueue_task(
                task_type="evaluation",
                entity_id=evaluation.id,
                user_id=owner_id,
                celery_task_name="src.tasks.evaluation.run_evaluation_task",
                celery_task_args=(evaluation.id,),
                on_before_publish=link,
            )

            return _to_response_async(evaluation, new_task)
        finally:
            try:
                session.close()
            finally:
                ownership.close()

    def delete_evaluation_async(self, evaluation_id: str, owner_id: str) -> None:
        """Delete a stopped evaluation and its owned terminal task."""
        self._delete_evaluation(evaluation_id, owner_id, None, remove_task=True)

    # -- lifecycle -----------------------------------------------------------

    def start_evaluation(self, evaluation_id: str, owner_id: str) -> EvaluationResponse:
        """Enqueue the evaluation for asynchronous execution by a Celery worker.

        The evaluation stays ``pending`` until a worker picks it up and marks it
        ``running``; the API process no longer runs a simulated executor inline.
        """
        session = self._session()
        try:
            task_manager = TaskManager(session)
            evaluation = self._owned_task(session, evaluation_id, owner_id)
            if evaluation.status != "pending":
                raise ValueError(f"Cannot start task in {evaluation.status} status")
            if self._is_enqueued(session, evaluation):
                raise ValueError("Cannot start task already queued or running")
            previous_async_task_id = evaluation.async_task_id

            def link(async_task: AsyncTask) -> None:
                # 与候选 AsyncTask 同一事务占位；失去竞争时回滚候选，禁止发布。
                claimed = (
                    session.query(Evaluation)
                    .filter(
                        Evaluation.id == evaluation_id,
                        Evaluation.user_id == owner_id,
                        Evaluation.status == "pending",
                        Evaluation.async_task_id == previous_async_task_id,
                    )
                    .update(
                        {Evaluation.async_task_id: async_task.id, Evaluation.updated_at: utcnow()},
                        synchronize_session=False,
                    )
                )
                if claimed != 1:
                    session.rollback()
                    raise ValueError("Cannot start task whose state or queue linkage has changed")
                session.refresh(evaluation)

            async_task = task_manager.enqueue_task(
                task_type="evaluation",
                entity_id=evaluation.id,
                user_id=owner_id,
                celery_task_name="src.tasks.evaluation.run_evaluation_task",
                celery_task_args=(evaluation.id,),
                on_before_publish=link,
            )
            return _to_response_async(evaluation, async_task)
        finally:
            session.close()

    def cancel_evaluation(self, evaluation_id: str, owner_id: str) -> EvaluationResponse:
        """Cancel an evaluation, revoking its Celery task when one is linked."""
        session = self._session()
        try:
            evaluation = self._owned_task(session, evaluation_id, owner_id)
            task_manager = TaskManager(session)
            async_task = None
            if evaluation.async_task_id:
                # Revoke the Celery task and mark the AsyncTask cancelled.
                async_task = task_manager.cancel_task(evaluation.async_task_id, evaluation.user_id)
            else:
                from api.services.artifact_service import _owned

                evaluation = _owned(session, evaluation_id, owner_id, lock=True)
                if evaluation.status != "running":
                    raise ValueError(f"Cannot cancel task in {evaluation.status} status")
            evaluation.status = "cancelled"
            evaluation.updated_at = utcnow()
            if async_task is None:
                task_manager._stage_evaluation_publication(evaluation)
            task_manager._commit()
            return _to_response_async(evaluation, async_task)
        finally:
            session.close()

    def get_progress(self, evaluation_id: str, owner_id: str) -> ProgressInfo:
        """Get task execution progress."""
        with self._session() as session:
            task = self._owned_task(session, evaluation_id, owner_id)
            percentage = _compute_percentage(
                task.completed_count, task.problem_count, len(task.strategy_names)
            )
            return ProgressInfo(
                current=task.completed_count,
                total=task.problem_count,
                message=None,
                completed=task.completed_count,
                percentage=percentage,
            )

    # -- lifecycle hygiene ---------------------------------------------------

    def close(self) -> None:
        """Release pooled connections (lifespan shutdown hygiene)."""
        self._engine.dispose()
