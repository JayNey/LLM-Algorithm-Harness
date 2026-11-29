"""Celery 任务单元测试

测试 run_evaluation_task 的核心功能，包括任务生命周期管理、进度报告和错误处理。
"""

import uuid
from decimal import Decimal
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from api.db.models import AsyncTask, Base, Evaluation, EvaluationResult
from api.db.models import Problem as ORMProblem
from src.harness import AlgorithmHarness
from src.models import ExecutionResult, LLMConfig, Problem
from src.models import Problem as DomainProblem
from src.task_service import TaskService, TaskUnit
from src.tasks.evaluation import run_evaluation_task


@pytest.fixture(autouse=True)
def no_uploaded_problems(tmp_path, monkeypatch):
    """These unit tests mock auth storage; private uploads are covered by HTTP integration tests."""
    monkeypatch.chdir(tmp_path)
    with (
        patch("api.files.store.FileStore.dataset", return_value=[]),
        patch("src.task_manager.celery_app.send_task"),
        patch(
            "src.tasks.evaluation.get_artifact_service",
            side_effect=RuntimeError("Harness-only fixture has no file transport"),
        ),
    ):
        yield


@pytest.fixture
def db_session():
    """创建内存数据库会话用于测试。"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def evaluation_setup(db_session):
    """创建测试用的 Evaluation 和 AsyncTask 记录"""
    evaluation_id = str(uuid.uuid4())
    user_id = "test_user"

    # 创建 AsyncTask
    async_task = AsyncTask(
        id=str(uuid.uuid4()),
        celery_task_id="celery-123",
        task_type="evaluation",
        entity_id=evaluation_id,
        user_id=user_id,
        status="pending",
    )
    db_session.add(async_task)

    # 创建 Evaluation
    evaluation = Evaluation(
        id=evaluation_id,
        user_id=user_id,
        status="pending",
        strategy_names=["strategy_a"],
        problem_ids=["problem_1"],
        problem_count=1,
        async_task_id=async_task.id,
    )
    db_session.add(evaluation)
    db_session.commit()

    return {
        "evaluation_id": evaluation_id,
        "user_id": user_id,
        "async_task_id": async_task.id,
        "evaluation": evaluation,
        "async_task": async_task,
    }


class TestRunEvaluationTask:
    """测试 run_evaluation_task 核心功能"""

    @pytest.mark.parametrize("status", ["paused", "cancelled", "completed", "failed"])
    def test_delivery_cannot_restart_stopped_or_terminal_task(
        self, db_session, evaluation_setup, status
    ):
        task = evaluation_setup["async_task"]
        task.status = status
        evaluation_setup["evaluation"].status = status
        db_session.commit()
        run_evaluation_task.push_request(id=task.celery_task_id)
        try:
            with (
                patch("src.tasks.evaluation.get_db_session", return_value=db_session),
                patch("src.tasks.evaluation._resolve_execution_context") as resolve,
            ):
                result = run_evaluation_task.run(evaluation_setup["evaluation_id"])
            assert result["status"] == status
            resolve.assert_not_called()
        finally:
            run_evaluation_task.pop_request()

    def test_old_delivery_cannot_start_new_pending_generation(self, db_session, evaluation_setup):
        run_evaluation_task.push_request(id="old-message")
        try:
            with (
                patch("src.tasks.evaluation.get_db_session", return_value=db_session),
                patch("src.tasks.evaluation._resolve_execution_context") as resolve,
            ):
                result = run_evaluation_task.run(evaluation_setup["evaluation_id"])
            assert result["status"] == "pending"
            resolve.assert_not_called()
        finally:
            run_evaluation_task.pop_request()

    @pytest.mark.parametrize("raises", [False, True])
    def test_old_execution_cannot_finish_new_generation(self, db_session, evaluation_setup, raises):
        def resume_elsewhere(**kwargs):
            task = db_session.get(AsyncTask, evaluation_setup["async_task_id"])
            task.celery_task_id = "new-message"
            task.status = "pending"
            db_session.get(Evaluation, evaluation_setup["evaluation_id"]).status = "pending"
            db_session.commit()
            if raises:
                raise RuntimeError("late old failure")
            return Mock(state="completed", completed_units=0, total_units=1)

        with (
            patch("src.tasks.evaluation.get_db_session", return_value=db_session),
            patch("src.tasks.evaluation._resolve_execution_context"),
            patch("src.tasks.evaluation._build_harness", return_value=(Mock(), {}, {})),
            patch("src.tasks.evaluation.TaskService") as service,
        ):
            service.return_value.get.side_effect = FileNotFoundError()
            service.return_value.run.side_effect = resume_elsewhere
            if raises:
                with pytest.raises(RuntimeError, match="late old failure"):
                    run_evaluation_task(evaluation_setup["evaluation_id"])
            else:
                assert run_evaluation_task(evaluation_setup["evaluation_id"])["status"] == "pending"
        task = db_session.get(AsyncTask, evaluation_setup["async_task_id"])
        assert task.status == "pending"
        assert task.celery_task_id == "new-message"
        assert db_session.get(Evaluation, evaluation_setup["evaluation_id"]).status == "pending"

    def test_run_evaluation_task_success(self, db_session, evaluation_setup):
        """验证任务成功执行完整流程"""
        evaluation_id = evaluation_setup["evaluation_id"]

        # Mock TaskManager
        with patch("src.tasks.evaluation.TaskManager") as MockTaskManager:
            mock_task_manager = Mock()
            MockTaskManager.return_value = mock_task_manager

            # Mock TaskService
            with patch("src.tasks.evaluation.TaskService") as MockTaskService:
                mock_task_service = Mock()
                MockTaskService.return_value = mock_task_service

                # Mock TaskService.create 返回一个模拟的 TaskRecord
                mock_record = Mock()
                mock_record.run_id = "test-run-id"
                mock_record.state = "completed"
                mock_record.completed_units = 1
                mock_record.total_units = 1
                mock_task_service.create.return_value = mock_record
                mock_task_service.run.return_value = mock_record
                mock_task_service.get.side_effect = FileNotFoundError()

                # Mock database session
                with (
                    patch("src.tasks.evaluation.get_db_session") as mock_get_db,
                    patch("src.tasks.evaluation._resolve_execution_context") as mock_ctx,
                    patch("src.tasks.evaluation._build_harness") as mock_build,
                ):
                    mock_get_db.return_value = db_session
                    # 这些用例聚焦编排 + 终态映射（TaskService 已 mock），短路真实
                    # 凭证/题目解析与 harness 构造（避免触网 / 起 docker）。
                    mock_ctx.return_value = Mock(problem_map={})
                    mock_build.return_value = (Mock(), {}, {})

                    # When: 执行任务
                    result = run_evaluation_task(evaluation_id)

        # Then: 返回正确的结果
        assert result["evaluation_id"] == evaluation_id
        assert result["status"] == "completed"
        assert result["completed_units"] == 1
        assert result["total_units"] == 1

    def test_run_evaluation_task_evaluation_not_found(self, db_session):
        """验证评估不存在时抛出 ValueError"""
        evaluation_id = "non-existent-id"

        with patch("src.tasks.evaluation.get_db_session") as mock_get_db:
            mock_get_db.return_value = db_session

            # When/Then: 执行任务应该抛出 ValueError
            with pytest.raises(ValueError, match="Evaluation .* not found"):
                run_evaluation_task(evaluation_id)

    def test_run_evaluation_task_empty_strategies(self, db_session, evaluation_setup):
        """验证 strategy_names 为空时抛出 ValueError"""
        evaluation_id = evaluation_setup["evaluation_id"]
        evaluation = evaluation_setup["evaluation"]
        evaluation.strategy_names = []
        db_session.commit()

        with patch("src.tasks.evaluation.get_db_session") as mock_get_db:
            mock_get_db.return_value = db_session

            # When/Then: 执行任务应该抛出 ValueError
            with pytest.raises(ValueError, match="strategy_names cannot be empty"):
                run_evaluation_task(evaluation_id)

    def test_run_evaluation_task_empty_problems(self, db_session, evaluation_setup):
        """验证 problem_ids 为空时抛出 ValueError"""
        evaluation_id = evaluation_setup["evaluation_id"]
        evaluation = evaluation_setup["evaluation"]
        evaluation.problem_ids = []
        db_session.commit()

        with patch("src.tasks.evaluation.get_db_session") as mock_get_db:
            mock_get_db.return_value = db_session

            # When/Then: 执行任务应该抛出 ValueError
            with pytest.raises(ValueError, match="problem_ids cannot be empty"):
                run_evaluation_task(evaluation_id)

    def test_run_evaluation_task_paused_state(self, db_session, evaluation_setup):
        """验证任务暂停状态正确处理"""
        evaluation_id = evaluation_setup["evaluation_id"]

        with patch("src.tasks.evaluation.TaskManager") as MockTaskManager:
            mock_task_manager = Mock()
            MockTaskManager.return_value = mock_task_manager

            with patch("src.tasks.evaluation.TaskService") as MockTaskService:
                mock_task_service = Mock()
                MockTaskService.return_value = mock_task_service

                # 模拟暂停状态
                mock_record = Mock()
                mock_record.run_id = "test-run-id"
                mock_record.state = "paused"
                mock_record.completed_units = 1
                mock_record.total_units = 2
                mock_task_service.create.return_value = mock_record
                mock_task_service.run.return_value = mock_record
                mock_task_service.get.side_effect = FileNotFoundError()

                with (
                    patch("src.tasks.evaluation.get_db_session") as mock_get_db,
                    patch("src.tasks.evaluation._resolve_execution_context") as mock_ctx,
                    patch("src.tasks.evaluation._build_harness") as mock_build,
                ):
                    mock_get_db.return_value = db_session
                    # 这些用例聚焦编排 + 终态映射（TaskService 已 mock），短路真实
                    # 凭证/题目解析与 harness 构造（避免触网 / 起 docker）。
                    mock_ctx.return_value = Mock(problem_map={})
                    mock_build.return_value = (Mock(), {}, {})

                    # When: 执行任务
                    result = run_evaluation_task(evaluation_id)

        # Then: 返回暂停状态
        assert result["status"] == "paused"
        assert result["completed_units"] == 1
        assert result["total_units"] == 2

    def test_run_evaluation_task_resume_from_paused(self, db_session, evaluation_setup):
        """验证从暂停状态恢复任务"""
        evaluation_id = evaluation_setup["evaluation_id"]

        with patch("src.tasks.evaluation.TaskManager") as MockTaskManager:
            mock_task_manager = Mock()
            MockTaskManager.return_value = mock_task_manager

            with patch("src.tasks.evaluation.TaskService") as MockTaskService:
                mock_task_service = Mock()
                MockTaskService.return_value = mock_task_service

                # 模拟已存在的暂停任务
                existing_record = Mock()
                existing_record.state = "paused"
                existing_record.units = []
                mock_task_service.get.return_value = existing_record

                # 恢复后完成
                completed_record = Mock()
                completed_record.run_id = "test-run-id"
                completed_record.state = "completed"
                completed_record.completed_units = 2
                completed_record.total_units = 2
                mock_task_service.run.return_value = completed_record

                with (
                    patch("src.tasks.evaluation.get_db_session") as mock_get_db,
                    patch("src.tasks.evaluation._resolve_execution_context") as mock_ctx,
                    patch("src.tasks.evaluation._build_harness") as mock_build,
                ):
                    mock_get_db.return_value = db_session
                    # 这些用例聚焦编排 + 终态映射（TaskService 已 mock），短路真实
                    # 凭证/题目解析与 harness 构造（避免触网 / 起 docker）。
                    mock_ctx.return_value = Mock(problem_map={})
                    mock_build.return_value = (Mock(), {}, {})

                    # When: 执行任务
                    result = run_evaluation_task(evaluation_id)

        # Then: 任务完成
        assert result["status"] == "completed"
        assert result["completed_units"] == 2

        # 验证使用了 resume=True
        assert mock_task_service.run.call_args.kwargs["resume"] is True


class TestCreateTaskUnits:
    """测试 _create_task_units 辅助函数"""

    def test_create_task_units_single_strategy_single_problem(self):
        """验证单个策略和单个问题生成一个单元"""
        from src.tasks.evaluation import _create_task_units

        units = _create_task_units(["strategy_a"], ["problem_1"])

        assert len(units) == 1
        assert units[0].strategy == "strategy_a"
        assert units[0].problem_id == "problem_1"
        assert units[0].repeat_index == 0

    def test_create_task_units_multiple_strategies_multiple_problems(self):
        """验证多个策略和多个问题生成笛卡尔积"""
        from src.tasks.evaluation import _create_task_units

        units = _create_task_units(
            ["strategy_a", "strategy_b"], ["problem_1", "problem_2", "problem_3"]
        )

        # 2 策略 × 3 问题 = 6 单元
        assert len(units) == 6

        # 验证笛卡尔积
        strategies = [u.strategy for u in units]
        problems = [u.problem_id for u in units]

        assert strategies.count("strategy_a") == 3
        assert strategies.count("strategy_b") == 3
        assert problems.count("problem_1") == 2
        assert problems.count("problem_2") == 2
        assert problems.count("problem_3") == 2


@pytest.fixture
def session_factory():
    """返回绑定内存库的 sessionmaker（ProblemStore 构造入参）。"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


@pytest.fixture
def make_evaluation():
    """构造未持久化的 Evaluation 实例，字段可覆盖。"""

    def _make(**overrides):
        params = {
            "id": str(uuid.uuid4()),
            "user_id": "test_user",
            "model": "test-model",
            "api_key_id": "key-1",
            "problem_ids": ["p1"],
            "strategy_names": ["strategy_a"],
        }
        params.update(overrides)
        return Evaluation(**params)

    return _make


class TestResolveExecutionContext:
    """测试 _resolve_execution_context fail-fast 解析（model + 凭证 + 题目）。

    凭证与题目均通过 mock/fake 隔离，绝不发起在线调用或真实凭证解密。
    """

    def test_missing_model_fails_fast(self, make_evaluation, session_factory):
        """model 缺失时立即抛 ValueError（含 'no model'）。"""
        from src.tasks.evaluation import _resolve_execution_context

        ev = make_evaluation(model=None)
        with pytest.raises(ValueError, match="no model"):
            _resolve_execution_context(ev, session_factory)

    def test_missing_api_key_fails_fast(self, make_evaluation, session_factory):
        """api_key_id 缺失时在解密前 fail-fast（含 'Credential unavailable'）。"""
        from src.tasks.evaluation import _resolve_execution_context

        ev = make_evaluation(model="m", api_key_id=None)
        with (
            patch("api.auth.config.AuthSettings"),
            patch("api.auth.service.AuthService") as MockAuth,
        ):
            MockAuth.return_value.llm_config.side_effect = AssertionError(
                "llm_config must not be reached without an api_key_id"
            )
            with pytest.raises(ValueError, match="Credential unavailable"):
                _resolve_execution_context(ev, session_factory)

    def test_credential_unresolvable_fails_fast(self, make_evaluation, session_factory):
        """凭证不可解析时把 HTTPException 转成 ValueError（含 'Credential unavailable'）。"""
        from src.tasks.evaluation import _resolve_execution_context

        ev = make_evaluation(model="m", api_key_id="bad")
        with (
            patch("api.auth.config.AuthSettings"),
            patch("api.auth.service.AuthService") as MockAuth,
        ):
            MockAuth.return_value.llm_config.side_effect = HTTPException(403, "nope")
            with pytest.raises(ValueError, match="Credential unavailable"):
                _resolve_execution_context(ev, session_factory)

    def test_missing_problem_recorded_not_fatal(self, make_evaluation, session_factory):
        """题目缺失记入 missing_problems；命中的 ORM 行转成 domain Problem 入 problem_map。"""
        from src.tasks.evaluation import _resolve_execution_context

        ev = make_evaluation(model="m", problem_ids=["p1", "missing"])
        credential = LLMConfig(provider="openai", api_key="test", model="m")
        orm_row = ORMProblem(
            id="row-1",
            problem_id="p1",
            title="Two Sum",
            description="Return indices of the two numbers that add up to the target.",
            difficulty="easy",
            tags=["array"],
            constraints=None,
            test_cases=[{"input": {"nums": [2, 7], "target": 9}, "expected_output": [0, 1]}],
            # 真实落库形状：data/problems.json 无 source_platform/source_url 键 → 列为 NULL
            source_platform=None,
            source_url=None,
        )

        class _FakeStore:
            def __init__(self, _session_factory):
                pass

            def get_by_problem_id(self, problem_id):
                return orm_row if problem_id == "p1" else None

        with (
            patch("api.auth.config.AuthSettings"),
            patch("api.auth.service.AuthService") as MockAuth,
        ):
            MockAuth.return_value.llm_config.return_value = credential
            with patch("api.db.problem_store.ProblemStore", _FakeStore):
                ctx = _resolve_execution_context(ev, session_factory)

        assert ctx.llm_config.model == credential.model
        assert ctx.llm_config.timeout == 60
        assert "missing" in ctx.missing_problems
        assert "p1" in ctx.problem_map
        # ORM 行必须被转换成 domain src.models.Problem（供 _execute_problem 消费）
        converted = ctx.problem_map["p1"]
        assert isinstance(converted, DomainProblem)
        assert converted.public_test_cases
        assert converted.hidden_test_cases == []
        assert converted.migration_status == "legacy_test_cases_as_public"
        # ORM 列为 NULL 时省略该键 → domain 默认值生效（非 Optional 字段不接受显式 None）
        assert converted.source_platform == "legacy"
        assert converted.source_url is None

    def test_invalid_problem_row_recorded_as_missing(self, make_evaluation, session_factory):
        """ORM 行数据非法（description 短于 min_length=10）→ ValidationError → 并入 missing。"""
        from src.tasks.evaluation import _resolve_execution_context

        ev = make_evaluation(model="m", problem_ids=["bad"])
        bad_row = ORMProblem(
            id="row-2",
            problem_id="bad",
            title="Bad",
            description="",  # 短于 domain Problem.description 的 min_length=10
            difficulty="easy",
            tags=[],
            constraints=None,
            test_cases=[{"input": {"x": 1}, "expected_output": 1}],
            source_platform=None,
            source_url=None,
        )

        class _FakeStore:
            def __init__(self, _session_factory):
                pass

            def get_by_problem_id(self, problem_id):
                return bad_row

        with (
            patch("api.auth.config.AuthSettings"),
            patch("api.auth.service.AuthService") as MockAuth,
        ):
            MockAuth.return_value.llm_config.return_value = LLMConfig(
                provider="openai", api_key="test", model="m"
            )
            with patch("api.db.problem_store.ProblemStore", _FakeStore):
                ctx = _resolve_execution_context(ev, session_factory)

        assert "bad" in ctx.missing_problems
        assert "bad" not in ctx.problem_map


@pytest.fixture
def make_unit():
    """构造 TaskUnit 实例，字段可覆盖（默认已完成单元）。"""

    def _make(**overrides):
        params = {
            "unit_id": str(uuid.uuid4()),
            "strategy": "strategy_a",
            "problem_id": "problem_1",
            "repeat_index": 0,
            "status": "completed",
        }
        params.update(overrides)
        return TaskUnit(**params)

    return _make


class TestRecordUnitResult:
    """测试 _record_unit_result 逐单元映射 + 幂等 upsert + 返回 cost。

    计数聚合（completed_count/failed_count）归 Task 6 的 on_unit_finished，
    本 helper 不设置 evaluation 计数，故此处不断言计数。
    """

    def test_record_completed_unit_upserts_and_counts(
        self, db_session, evaluation_setup, make_unit
    ):
        """完成单元写入 success 行 + metrics + 返回 cost；同键二次调用不新增行。"""
        from src.tasks.evaluation import _record_unit_result

        evaluation = evaluation_setup["evaluation"]
        unit = make_unit(
            problem_id="problem_1",
            strategy="strategy_a",
            status="completed",
            result={
                "status": "success",
                "total_tokens": 10,
                "execution_time_seconds": 1.5,
                "metadata": {"cost_usd": 0.01, "cost_unknown": False},
            },
        )

        cost = _record_unit_result(db_session, evaluation, unit)

        row = (
            db_session.query(EvaluationResult)
            .filter_by(
                evaluation_id=evaluation.id,
                problem_id=unit.problem_id,
                strategy_name=unit.strategy,
            )
            .one()
        )
        assert row.status == "success"
        assert row.metrics["total_tokens"] == 10
        assert row.metrics["success"] is True
        assert row.metrics["cost_usd"] == 0.01
        assert cost == 0.01

        # 同键二次调用不新增行
        _record_unit_result(db_session, evaluation, unit)
        assert db_session.query(EvaluationResult).count() == 1

    def test_record_failed_unit_writes_failed_row(self, db_session, evaluation_setup, make_unit):
        """失败单元写入 status='failed' 行、error_message 含原因、cost==0.0。"""
        from src.tasks.evaluation import _record_unit_result

        evaluation = evaluation_setup["evaluation"]
        unit = make_unit(
            status="failed",
            result=None,
            error="Problem x not found in problem store",
        )

        cost = _record_unit_result(db_session, evaluation, unit)

        row = db_session.query(EvaluationResult).one()
        assert row.status == "failed"
        assert row.metrics is None
        assert "not found" in row.error_message
        assert cost == 0.0


@pytest.fixture
def eval_ctx():
    """构造 _EvalContext：占位凭证 + 一道真实 domain Problem。

    ``api_key`` 为假值；真实 LLMClient 构造发生在 ``_prepare_strategy_runtime``
    内部，测试中已被 patch，因此绝不发起在线调用。
    """
    from src.tasks.evaluation import _EvalContext

    llm_config = LLMConfig(
        provider="openai", api_key=SecretStr("sk-placeholder"), model="test-model"
    )
    problem = Problem(
        problem_id="p1",
        title="Two Sum",
        description="Return indices of the two numbers that add up to the target.",
        difficulty="easy",
        public_test_cases=[{"input": {"nums": [2, 7], "target": 9}, "expected_output": [0, 1]}],
        hidden_test_cases=[{"input": {"nums": [3, 2], "target": 5}, "expected_output": [0, 1]}],
    )
    return _EvalContext(
        llm_config=llm_config,
        problem_map={"p1": problem},
        missing_problems=set(),
    )


@pytest.fixture
def harness_ctx(eval_ctx):
    """调用真实 _build_harness，但屏蔽 runtime 预建（禁 docker / 禁网）。

    返回 ``((harness, strategy_configs, runtimes), prepare_mock)``。
    """
    from src.tasks.evaluation import _build_harness

    forbidden = AssertionError("runtime pre-build must not touch sandbox or LLM client")
    prepare = Mock(return_value=(object(), object()))
    with (
        patch.object(AlgorithmHarness, "_prepare_strategy_runtime", prepare),
        patch("src.harness.SandboxExecutor", side_effect=forbidden),
        patch("src.harness.LLMClient", side_effect=forbidden),
    ):
        built = _build_harness(eval_ctx, ["vanilla", "chain_of_thought"])
    return built, prepare


class TestBuildHarness:
    """测试 _build_harness：诚实的 HarnessConfig + 每策略一次 runtime 预建。"""

    def test_build_harness_prepares_runtime_once_per_strategy(self, eval_ctx, harness_ctx):
        """配置不伪造预算/数据集，且每个策略各预建一次 runtime。"""
        from src.tasks.evaluation import _UNUSED_DATASET_PATH

        (harness, strategy_configs, runtimes), prepare = harness_ctx

        assert isinstance(harness, AlgorithmHarness)
        assert harness.config.llm_config is eval_ctx.llm_config
        assert harness.config.dataset_path == _UNUSED_DATASET_PATH
        assert harness.config.budget_cap_usd is None
        assert harness.config.enable_quality_analysis is False
        assert harness.budget_tracker is None

        assert list(strategy_configs) == ["vanilla", "chain_of_thought"]
        assert [sc.name for sc in strategy_configs.values()] == [
            "vanilla",
            "chain_of_thought",
        ]
        assert harness.config.strategies == list(strategy_configs.values())

        # 每策略恰好一次，且传入的是对应 StrategyConfig
        assert prepare.call_count == len(strategy_configs)
        assert [call.args[0] for call in prepare.call_args_list] == list(strategy_configs.values())

        assert set(runtimes) == set(strategy_configs)
        for name in strategy_configs:
            assert runtimes[name] is prepare.return_value


class TestMakeWorker:
    """测试 _make_worker 返回的真实 worker 闭包（不引用 db / session）。"""

    def test_worker_returns_real_result_with_cost(
        self, monkeypatch, eval_ctx, harness_ctx, make_unit
    ):
        """worker 走 harness 真实执行路径并把真实 cost 写入 result.metadata。"""
        from src.tasks.evaluation import _make_worker

        (harness, strategy_configs, runtimes), _prepare = harness_ctx
        seen: dict[str, tuple] = {}

        def fake_execute(strategy_config, problem, strategy, sandbox):
            seen["args"] = (strategy_config, problem, strategy, sandbox)
            return ExecutionResult(
                problem_id=problem.problem_id,
                strategy=strategy_config.name,
                generated_code="def solution(**kw):\n    return 1",
                status="success",
            )

        monkeypatch.setattr(harness, "_execute_problem", fake_execute)
        monkeypatch.setattr(
            harness,
            "_estimate_cost",
            lambda results: (0.02, {"unknown_usage": False, "unknown_pricing": False}),
        )

        worker = _make_worker(harness, strategy_configs, runtimes, eval_ctx.problem_map)
        result = worker(make_unit(strategy="vanilla", problem_id="p1"))

        assert isinstance(result, ExecutionResult)
        assert result.status == "success"
        assert result.problem_id == "p1"
        assert result.strategy == "vanilla"
        assert result.metadata["cost_usd"] == 0.02
        assert result.metadata["cost_unknown"] is False

        # 真实 runtime 被复用（每策略一次预建），不重新构造
        assert seen["args"][0] is strategy_configs["vanilla"]
        assert seen["args"][1] is eval_ctx.problem_map["p1"]
        assert seen["args"][2:] == runtimes["vanilla"]

    def test_worker_missing_problem_raises(self, eval_ctx, harness_ctx, make_unit):
        """题库缺失的单元由 worker 抛出可审计的 ValueError。"""
        from src.tasks.evaluation import _make_worker

        (harness, strategy_configs, runtimes), _prepare = harness_ctx
        worker = _make_worker(harness, strategy_configs, runtimes, eval_ctx.problem_map)

        with pytest.raises(ValueError, match="not found in problem store"):
            worker(make_unit(strategy="vanilla", problem_id="ghost"))

    def test_worker_surfaces_invalid_row_reason(self, eval_ctx, harness_ctx, make_unit):
        """I-6：非法行（ValidationError）的原因经 missing_reasons 下传，不再伪装成 not found。

        修复前 ``_make_worker`` 无第 5 个参数 → 传 5 参抛 TypeError，本用例失败（RED）。
        """
        from src.tasks.evaluation import _make_worker

        (harness, strategy_configs, runtimes), _prepare = harness_ctx
        worker = _make_worker(
            harness,
            strategy_configs,
            runtimes,
            eval_ctx.problem_map,
            {"p_bad": "invalid/incomplete problem data: description: String too short"},
        )

        with pytest.raises(ValueError, match="invalid/incomplete problem data"):
            worker(make_unit(strategy="vanilla", problem_id="p_bad"))

    def test_worker_missing_row_still_reports_not_found(self, eval_ctx, harness_ctx, make_unit):
        """I-6 防回归：真缺失（row is None）单元仍报 not found in problem store。"""
        from src.tasks.evaluation import _make_worker

        (harness, strategy_configs, runtimes), _prepare = harness_ctx
        worker = _make_worker(
            harness,
            strategy_configs,
            runtimes,
            eval_ctx.problem_map,
            {"ghost": "not found in problem store"},
        )

        with pytest.raises(ValueError, match="not found in problem store"):
            worker(make_unit(strategy="vanilla", problem_id="ghost"))


# ---------------------------------------------------------------------------
# Task 6: run_evaluation_task 真实执行集成测试（不触网、不起 docker、不 mock TaskService）
# ---------------------------------------------------------------------------


class _HarnessControl:
    """集成测试中对 harness 替身行为的可调控制。"""

    def __init__(self):
        self.cost = 0.01
        self.cost_meta = {"unknown_usage": False, "unknown_pricing": False}
        self.execute_status = "success"
        self.execute_calls: list[tuple[str, str]] = []


@pytest.fixture
def integration_harness(monkeypatch, tmp_path, auth_ok):
    """patch harness 执行/定价/runtime 与 celery update_state，并隔离 TaskService 文件写入。

    TaskService 用相对 ``root=f"data/tasks/{id}"``，chdir 到 tmp_path 隔离产物；
    worker 真实跑在 executor 线程但只读 problem_map/harness 替身，不触碰 db。
    """
    auth_ok.model = "gpt-4o"
    control = _HarnessControl()
    monkeypatch.chdir(tmp_path)

    def fake_prepare(self, strategy_config):
        return (object(), object())

    def fake_execute(self, strategy_config, problem, strategy, sandbox):
        control.execute_calls.append((strategy_config.name, problem.problem_id))
        return ExecutionResult(
            problem_id=problem.problem_id,
            strategy=strategy_config.name,
            generated_code="def solution(**kw):\n    return 1",
            status=control.execute_status,
            total_tokens=10,
            execution_time_seconds=0.5,
            difficulty=problem.difficulty,
        )

    def fake_estimate(self, results):
        return (control.cost, control.cost_meta)

    monkeypatch.setattr(AlgorithmHarness, "_prepare_strategy_runtime", fake_prepare)
    monkeypatch.setattr(AlgorithmHarness, "_execute_problem", fake_execute)
    monkeypatch.setattr(AlgorithmHarness, "_estimate_cost", fake_estimate)
    monkeypatch.setattr(run_evaluation_task, "update_state", lambda *a, **k: None)
    return control


@pytest.fixture
def auth_ok():
    """patch AuthService 返回合法 LLMConfig（不触网、不解密真实凭证）。"""
    llm = LLMConfig(provider="openai", api_key=SecretStr("sk-test"), model="test-model")
    with (
        patch("api.auth.config.AuthSettings"),
        patch("api.auth.service.AuthService") as MockAuth,
    ):
        MockAuth.return_value.llm_config.return_value = llm
        yield llm


@pytest.fixture
def auth_bad():
    """patch AuthService.llm_config 抛 HTTPException（凭证不可解析）。"""
    with (
        patch("api.auth.config.AuthSettings"),
        patch("api.auth.service.AuthService") as MockAuth,
    ):
        MockAuth.return_value.llm_config.side_effect = HTTPException(403, "nope")
        yield


def _seed_problem(db, problem_id):
    """seed 一行真实 ORM Problem（让 _resolve_execution_context + 转换真实跑通）。"""
    db.add(
        ORMProblem(
            id=str(uuid.uuid4()),
            problem_id=problem_id,
            title=f"Title {problem_id}",
            description="Return indices of the two numbers that add up to the target.",
            difficulty="easy",
            tags=["array"],
            constraints=None,
            test_cases=[{"input": {"nums": [2, 7], "target": 9}, "expected_output": [0, 1]}],
            # 真实导入形状：data/problems.json 的记录不含 source_platform/source_url
            # 键，导入后 ORM 列为 NULL，seed 必须与之一致（否则掩盖转换缺陷）。
            source_platform=None,
            source_url=None,
        )
    )


def _seed_evaluation(
    db, *, problem_ids, strategy_names, budget_cap_usd=None, seed_problem_ids=None
):
    """seed Evaluation + AsyncTask + 对应 ORM Problem 行并 commit，返回 evaluation_id。

    ``seed_problem_ids`` 默认与 ``problem_ids`` 相同；显式传入其子集可模拟「题库中
    缺失部分题目」（评估声明了 problem_id，但库里没有对应 ORM 行）。
    """
    evaluation_id = str(uuid.uuid4())
    async_task = AsyncTask(
        id=str(uuid.uuid4()),
        celery_task_id=f"celery-{evaluation_id}",
        task_type="evaluation",
        entity_id=evaluation_id,
        user_id="test_user",
        status="pending",
    )
    db.add(async_task)
    db.add(
        Evaluation(
            id=evaluation_id,
            user_id="test_user",
            status="pending",
            model="test-model",
            api_key_id="key-1",
            strategy_names=strategy_names,
            problem_ids=problem_ids,
            problem_count=len(problem_ids),
            budget_cap_usd=budget_cap_usd,
            async_task_id=async_task.id,
        )
    )
    for pid in problem_ids if seed_problem_ids is None else seed_problem_ids:
        _seed_problem(db, pid)
    db.commit()
    return evaluation_id


def _reload(db, model, id_):
    db.expunge_all()
    return db.query(model).filter_by(id=id_).first()


class TestRunEvaluationTaskIntegration:
    """run_evaluation_task 经真实 TaskService 编排 + 真实 harness 执行路径的集成测试。"""

    def test_active_delivery_never_enters_execution(
        self, db_session, integration_harness, auth_ok, tmp_path, monkeypatch
    ):
        import hashlib
        from pathlib import Path

        from celery.exceptions import Retry

        from src.utils.file_lock import exclusive_lock

        monkeypatch.chdir(tmp_path)
        eid = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
        task = db_session.query(AsyncTask).filter_by(entity_id=eid).one()
        task.status = "running"
        db_session.commit()
        lock = Path("data/tasks/.execution") / (hashlib.sha256(eid.encode()).hexdigest() + ".lock")
        lock.parent.mkdir(parents=True)
        with lock.open("a", encoding="utf-8") as stream, exclusive_lock(stream):
            with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
                with pytest.raises(Retry):
                    run_evaluation_task.run(eid)
        assert integration_harness.execute_calls == []
        assert db_session.query(EvaluationResult).count() == 0
        assert db_session.get(Evaluation, eid).spent_usd == 0

    @pytest.mark.parametrize("entry", ["task", "evaluation"])
    def test_resume_rejects_live_executor(self, db_session, integration_harness, entry):
        from api.services.evaluation_service import EvaluationService
        from src.task_manager import TaskManager, evaluation_execution

        eid = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
        task = db_session.query(AsyncTask).filter_by(entity_id=eid).one()
        task.status = "paused"
        db_session.get(Evaluation, eid).status = "paused"
        db_session.commit()
        generation = task.celery_task_id
        with evaluation_execution(eid):
            with pytest.raises(ValueError, match="not stopped"):
                if entry == "task":
                    TaskManager(db_session).resume_task(task.id, "test_user")
                else:
                    service = EvaluationService.__new__(EvaluationService)
                    service._session = lambda: db_session
                    service.resume_evaluation(eid, "test_user")
        assert db_session.get(AsyncTask, task.id).celery_task_id == generation
        assert db_session.get(Evaluation, eid).status == "paused"
        from src.task_manager import EvaluationExecutionBusy, celery_app

        def publish(*args, **kwargs):
            # The resume owns the lock through commit and broker publication,
            # so another resume/worker cannot race the linkage or generation.
            with pytest.raises(EvaluationExecutionBusy):
                with evaluation_execution(eid):
                    pass

        celery_app.send_task.side_effect = publish
        if entry == "task":
            resumed = TaskManager(db_session).resume_task(task.id, "test_user")
            assert resumed.status == "pending"
            assert resumed.celery_task_id != generation
        else:
            resumed = service.resume_evaluation(eid, "test_user")
            assert resumed.status == "pending"
            assert db_session.get(Evaluation, eid).async_task_id != task.id

    def test_unsupported_lock_platform_refuses_execution(self, tmp_path, monkeypatch):
        from src.utils import file_lock

        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(file_lock, "fcntl", None)
        monkeypatch.setattr(file_lock, "msvcrt", None)
        with pytest.raises(RuntimeError, match="locking is required"):
            run_evaluation_task.run("unsupported")
        assert not (tmp_path / "data/tasks/unsupported").exists()

    def test_cancel_retains_execution_until_inflight_call_finishes(self, tmp_path, monkeypatch):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        from src.task_manager import EvaluationExecutionBusy, evaluation_execution

        monkeypatch.chdir(tmp_path)
        service = TaskService(tmp_path / "checkpoint")
        service.create(
            run_id="run",
            config_fingerprint="c",
            dataset_fingerprint="d",
            units=[TaskUnit(unit_id="u", strategy="vanilla", problem_id="p")],
        )
        entered, cancelled, release = Event(), Event(), Event()
        save = service.store.save

        def save_cancel(record):
            save(record)
            if record.state == "cancelled":
                cancelled.set()

        monkeypatch.setattr(service.store, "save", save_cancel)

        def worker(unit):
            entered.set()
            assert release.wait(10)
            return {"cost_usd": 0.01}

        def run():
            with evaluation_execution("eval"):
                return service.run("run", worker, wait_on_cancel=True)

        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(run)
            try:
                assert entered.wait(10)
                service.request_cancel("run")
                assert cancelled.wait(10)
                with pytest.raises(EvaluationExecutionBusy):
                    with evaluation_execution("eval"):
                        pass
                assert not result.done()
            finally:
                release.set()
            assert result.result(timeout=10).state == "cancelled"
        with evaluation_execution("eval"):
            assert service.get("run").state == "cancelled"

    @pytest.mark.parametrize("crash", [False, True])
    def test_independent_workers_exclude_duplicates_and_recover_process_death(
        self, integration_harness, auth_ok, monkeypatch, tmp_path, crash
    ):
        import multiprocessing
        import time

        from celery.exceptions import Retry

        from src.tasks import evaluation as module

        if "fork" not in multiprocessing.get_all_start_methods():
            pytest.skip("Inherited provider doubles require POSIX fork")
        context = multiprocessing.get_context("fork")
        url = f"sqlite:///{tmp_path / 'workers.sqlite'}"
        engine = create_engine(url)
        Base.metadata.create_all(engine)
        with sessionmaker(engine)() as db:
            eid = _seed_evaluation(db, problem_ids=["p1"], strategy_names=["vanilla"])
            generation = db.query(AsyncTask).filter_by(entity_id=eid).one().celery_task_id
        engine.dispose()
        entered = context.Event()
        release = tmp_path / "release-provider"
        outcomes = context.Queue()
        calls = tmp_path / "provider-calls"
        execute = AlgorithmHarness._execute_problem

        def provider(self, *args):
            with calls.open("a", encoding="utf-8") as stream:
                stream.write("paid-call\n")
            entered.set()
            deadline = time.monotonic() + 15
            while not release.exists():
                assert time.monotonic() < deadline
                time.sleep(0.01)
            return execute(self, *args)

        monkeypatch.setattr(AlgorithmHarness, "_execute_problem", provider)

        def run():
            worker_engine = create_engine(url)
            module.get_db_session = sessionmaker(worker_engine)
            run_evaluation_task.push_request(
                id=generation, called_directly=False, is_eager=True, retries=100
            )
            try:
                outcomes.put(run_evaluation_task.run(eid)["status"])
            except Retry:
                outcomes.put("retry")
            except Exception as exc:
                outcomes.put(type(exc).__name__ + ": " + str(exc))
            finally:
                run_evaluation_task.pop_request()
                worker_engine.dispose()

        first = context.Process(target=run)
        second = context.Process(target=run)
        try:
            first.start()
            assert entered.wait(15)
            second.start()
            assert outcomes.get(timeout=15) == "retry"
            second.join(15)
            assert second.exitcode == 0
            assert calls.read_text(encoding="utf-8").splitlines() == ["paid-call"]
            if crash:
                first.terminate()
                first.join(15)
                assert first.exitcode is not None
                release.touch()
                second = context.Process(target=run)
                second.start()
            else:
                release.touch()
            assert outcomes.get(timeout=15) == "completed"
            first.join(15)
            if crash:
                second.join(15)
                assert second.exitcode == 0
            else:
                assert first.exitcode == 0
            # Terminal redelivery cannot issue or bill another provider call.
            run()
            assert outcomes.get(timeout=15) == "completed"
            assert len(calls.read_text(encoding="utf-8").splitlines()) == (2 if crash else 1)
            with sessionmaker(create_engine(url))() as db:
                assert db.get(Evaluation, eid).spent_usd == pytest.approx(0.01)
                assert db.get(Evaluation, eid).completed_count == 1
                assert db.query(EvaluationResult).count() == 1
        finally:
            release.touch()
            for process in (first, second):
                if process.pid is not None:
                    if process.is_alive():
                        process.terminate()
                    process.join(15)
            outcomes.close()

    @pytest.mark.parametrize(
        "boundary", ["file_before", "file_after", "sql_before", "sql_after", "terminal_file"]
    )
    @pytest.mark.parametrize("count", [1, 2])
    def test_redelivery_reconciles_commit_windows(
        self, db_session, integration_harness, auth_ok, monkeypatch, boundary, count
    ):
        """Confirmed disk results survive every commit boundary without double billing."""
        from src.task_service import TaskStore
        from src.tasks import evaluation as module

        evaluation_id = _seed_evaluation(
            db_session, problem_ids=[f"p{i}" for i in range(count)], strategy_names=["vanilla"]
        )
        save = TaskStore.save
        record_result = module._record_unit_result
        commit = db_session.commit
        lost = False

        def crash():
            nonlocal lost
            lost = True
            raise SystemExit("commit window")

        def save_at_boundary(store, record):
            terminal = record.units[0].status == "completed"
            if not lost and terminal and boundary == "file_before":
                crash()
            save(store, record)
            if not lost and terminal and boundary == "file_after":
                crash()
            if not lost and record.state == "completed" and boundary == "terminal_file":
                crash()

        def record_at_boundary(db, ev, unit):
            cost = record_result(db, ev, unit)
            if not lost and boundary == "sql_before":
                crash()
            return cost

        def commit_at_boundary():
            has_result = db_session.query(EvaluationResult).count() > 0
            commit()
            if not lost and has_result and boundary == "sql_after":
                crash()

        with monkeypatch.context() as m:
            m.setattr(TaskStore, "save", save_at_boundary)
            m.setattr(module, "_record_unit_result", record_at_boundary)
            m.setattr(db_session, "commit", commit_at_boundary)
            with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
                with pytest.raises(SystemExit, match="commit window"):
                    run_evaluation_task.run(evaluation_id)
        assert lost
        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            result = run_evaluation_task.run(evaluation_id)
            # A duplicate delivery after completion cannot charge or execute again.
            again = run_evaluation_task.run(evaluation_id)
        ev = _reload(db_session, Evaluation, evaluation_id)
        assert result["status"] == again["status"] == ev.status == "completed"
        assert ev.completed_count == count
        assert ev.failed_count == 0
        assert db_session.query(EvaluationResult).count() == count
        assert ev.spent_usd == pytest.approx(count * integration_harness.cost)
        from api.db.models import EvaluationArtifactPublication

        publication = db_session.get(EvaluationArtifactPublication, evaluation_id)
        assert publication.snapshot["complete"] is True
        assert publication.snapshot["recorded_units"] == count
        calls = [("vanilla", f"p{i}") for i in range(count)]
        if boundary == "file_before":
            calls.insert(0, ("vanilla", "p0"))  # Unconfirmed execution may be retried.
        assert integration_harness.execute_calls == calls

    def test_recovered_cost_enforces_budget_before_dispatch(
        self, db_session, integration_harness, auth_ok
    ):
        evaluation_id = _seed_evaluation(
            db_session,
            problem_ids=["p1", "p2"],
            strategy_names=["vanilla"],
            budget_cap_usd=integration_harness.cost,
        )
        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            with patch("src.tasks.evaluation._record_unit_result", side_effect=SystemExit):
                with pytest.raises(SystemExit):
                    run_evaluation_task.run(evaluation_id)
            for _ in range(2):
                assert run_evaluation_task.run(evaluation_id)["status"] == "paused"
                ev = _reload(db_session, Evaluation, evaluation_id)
                assert ev.spent_usd == pytest.approx(integration_harness.cost)
                assert ev.completed_count == 1
                assert db_session.query(EvaluationResult).count() == 1
            assert integration_harness.execute_calls == [("vanilla", "p1")]

    def test_recovery_preserves_failed_checkpoint_unit(
        self, db_session, integration_harness, auth_ok
    ):
        evaluation_id = _seed_evaluation(
            db_session, problem_ids=["missing"], seed_problem_ids=[], strategy_names=["vanilla"]
        )
        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            with patch("src.tasks.evaluation._record_unit_result", side_effect=SystemExit):
                with pytest.raises(SystemExit):
                    run_evaluation_task.run(evaluation_id)
            assert run_evaluation_task.run(evaluation_id)["status"] == "failed"
        ev = _reload(db_session, Evaluation, evaluation_id)
        assert ev.failed_count == 1
        assert ev.completed_count == 0
        assert ev.spent_usd == 0
        row = db_session.query(EvaluationResult).one()
        assert row.status == "failed"
        assert "not found" in row.error_message
        assert integration_harness.execute_calls == []

    def test_redelivery_resumes_running_checkpoint(
        self, db_session, integration_harness, auth_ok, monkeypatch
    ):
        """Worker loss leaves running work on disk; redelivery keeps confirmed work."""
        evaluation_id = _seed_evaluation(
            db_session, problem_ids=["p1", "p2", "p3"], strategy_names=["vanilla"]
        )
        execute = AlgorithmHarness._execute_problem

        def lose_worker(self, strategy_config, problem, strategy, sandbox):
            if problem.problem_id == "p2":
                raise SystemExit("worker lost")
            return execute(self, strategy_config, problem, strategy, sandbox)

        monkeypatch.setattr(AlgorithmHarness, "_execute_problem", lose_worker)
        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            with pytest.raises(SystemExit, match="worker lost"):
                run_evaluation_task.run(evaluation_id)

        service = TaskService(root=f"data/tasks/{evaluation_id}")
        run_id = f"eval-{evaluation_id}"
        interrupted = service.get(run_id)
        assert interrupted.state == "running"
        assert [unit.status for unit in interrupted.units] == ["completed", "running", "queued"]
        ev = _reload(db_session, Evaluation, evaluation_id)
        assert ev.status == "running"
        assert ev.completed_count == 1
        assert ev.spent_usd == pytest.approx(integration_harness.cost)
        assert db_session.query(EvaluationResult).count() == 1

        monkeypatch.setattr(AlgorithmHarness, "_execute_problem", execute)
        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            result = run_evaluation_task.run(evaluation_id)

        ev = _reload(db_session, Evaluation, evaluation_id)
        assert result["status"] == ev.status == "completed"
        assert result["completed_units"] == ev.completed_count == 3
        assert ev.failed_count == 0
        assert ev.spent_usd == pytest.approx(3 * integration_harness.cost)
        assert db_session.get(AsyncTask, ev.async_task_id).status == "completed"
        assert db_session.query(EvaluationResult).count() == 3
        assert integration_harness.execute_calls == [
            ("vanilla", "p1"),
            ("vanilla", "p2"),
            ("vanilla", "p3"),
        ]
        resumed = service.get(run_id)
        assert resumed.state == "completed"
        assert [unit.unit_id for unit in resumed.units] == [
            unit.unit_id for unit in interrupted.units
        ]
        assert resumed.units[0] == interrupted.units[0]
        assert resumed.events[: len(interrupted.events)] == interrupted.events

    @pytest.mark.parametrize("mismatch", ["config_fingerprint", "dataset_fingerprint"])
    def test_redelivery_rejects_running_checkpoint_fingerprint_mismatch(
        self, db_session, integration_harness, auth_ok, mismatch
    ):
        """Recovering running work must still validate both fingerprints."""
        evaluation_id = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
        service = TaskService(root=f"data/tasks/{evaluation_id}")
        fingerprints = {
            "config_fingerprint": TaskService.config_fingerprint({"evaluation_id": evaluation_id}),
            "dataset_fingerprint": TaskService._hash_json(["p1"]),
        }
        fingerprints[mismatch] = "mismatched"
        record = service.create(
            run_id=f"eval-{evaluation_id}",
            units=[TaskUnit(unit_id="u1", strategy="vanilla", problem_id="p1")],
            **fingerprints,
        )
        record.state = "running"
        service.store.save(record)
        before = service.store.path_for(record.run_id).read_bytes()

        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            with pytest.raises(ValueError, match="fingerprint does not match"):
                run_evaluation_task.run(evaluation_id)

        assert service.store.path_for(record.run_id).read_bytes() == before
        assert integration_harness.execute_calls == []
        assert db_session.query(EvaluationResult).count() == 0
        ev = _reload(db_session, Evaluation, evaluation_id)
        assert ev.status == "failed"
        assert db_session.get(AsyncTask, ev.async_task_id).status == "failed"

    def test_run_evaluation_task_completes_all_units(
        self, db_session, integration_harness, auth_ok
    ):
        """多单元全 success → completed、计数正确、每单元一行真实结果、spent_usd>0、无 mock。"""
        evaluation_id = _seed_evaluation(
            db_session,
            problem_ids=["p1", "p2"],
            strategy_names=["vanilla", "chain_of_thought"],
        )
        with (
            patch("src.tasks.evaluation.TaskManager"),
            patch("src.tasks.evaluation.get_db_session", return_value=db_session),
        ):
            result = run_evaluation_task(evaluation_id)

        ev = _reload(db_session, Evaluation, evaluation_id)
        assert ev.status == "completed"
        assert ev.completed_count == 4
        assert ev.failed_count == 0
        assert db_session.query(EvaluationResult).count() == 4
        assert ev.spent_usd > 0
        assert result["status"] == "completed"
        assert result["completed_units"] == 4
        # 真实执行路径：4 个单元都经 harness._execute_problem
        assert len(integration_harness.execute_calls) == 4
        # 结果不含 mock，度量来自真实 ExecutionResult
        for row in db_session.query(EvaluationResult).all():
            assert row.status == "success"
            assert row.metrics["total_tokens"] == 10
            assert "mock" not in row.metrics

    def test_run_evaluation_task_credential_failure_no_results(
        self, db_session, integration_harness, auth_bad
    ):
        """凭证不可解析 → ValueError、evaluation.status=failed、无任何 EvaluationResult 行。"""
        evaluation_id = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
        with (
            patch("src.tasks.evaluation.TaskManager"),
            patch("src.tasks.evaluation.get_db_session", return_value=db_session),
        ):
            with pytest.raises(ValueError):
                run_evaluation_task(evaluation_id)

        ev = _reload(db_session, Evaluation, evaluation_id)
        assert ev.status == "failed"
        assert db_session.query(EvaluationResult).count() == 0
        assert integration_harness.execute_calls == []

    def test_run_evaluation_task_budget_pause(self, db_session, integration_harness, auth_ok):
        """budget_cap_usd 小于首单元 cost → 首单元后触顶 paused、未开始单元不执行。"""
        integration_harness.cost = 0.05
        evaluation_id = _seed_evaluation(
            db_session,
            problem_ids=["p1", "p2"],
            strategy_names=["vanilla"],
            budget_cap_usd=0.03,
        )
        with (
            patch("src.tasks.evaluation.TaskManager"),
            patch("src.tasks.evaluation.get_db_session", return_value=db_session),
        ):
            result = run_evaluation_task(evaluation_id)

        ev = _reload(db_session, Evaluation, evaluation_id)
        assert ev.status == "paused"
        assert ev.completed_count < 2
        assert result["status"] == "paused"
        # 严格在完成单元边界停止：仅首单元真实执行
        assert len(integration_harness.execute_calls) == 1

    @pytest.mark.parametrize("model,expected_units", [("unpriced-budget-model", 0), ("gpt-4o", 1)])
    def test_run_evaluation_task_unknown_pricing_honest(
        self, db_session, integration_harness, auth_ok, model, expected_units
    ):
        auth_ok.model = model
        integration_harness.cost = 0.0
        integration_harness.cost_meta = {"unknown_usage": True}
        evaluation_id = _seed_evaluation(
            db_session,
            problem_ids=["p1", "p2"],
            strategy_names=["vanilla"],
            budget_cap_usd=0.01,
        )
        with (
            patch("src.tasks.evaluation.TaskManager"),
            patch("src.tasks.evaluation.get_db_session", return_value=db_session),
        ):
            for _ in range(2):
                assert run_evaluation_task(evaluation_id)["status"] == "paused"
                ev = _reload(db_session, Evaluation, evaluation_id)
                assert ev.spent_usd == 0
                assert ev.completed_count == expected_units
                db_session.get(AsyncTask, ev.async_task_id).status = "pending"
                db_session.commit()
        assert len(integration_harness.execute_calls) == expected_units
        rows = db_session.query(EvaluationResult).all()
        assert len(rows) == expected_units
        assert all(row.metrics["cost_unknown"] for row in rows)

    def test_resume_after_pause_runs_only_remaining(self, db_session, integration_harness, auth_ok):
        """预算触顶 paused 后提高预算 resume：只跑剩余单元、不重复已完成单元。

        断言终态 completed、计数覆盖全部单元、EvaluationResult 无重复行、
        spent_usd 续增不重置，且每个单元经 harness 恰好真实执行一次。
        """
        # 首单元 cost=0.05 > budget_cap_usd=0.03 → 首单元后触顶 paused（仿 budget_pause）
        integration_harness.cost = 0.05
        evaluation_id = _seed_evaluation(
            db_session,
            problem_ids=["p1", "p2"],
            strategy_names=["vanilla"],
            budget_cap_usd=0.03,
        )
        total_units = 2  # 1 策略 × 2 题目

        # 第一次执行：预算触顶 → paused，仅完成首单元
        with (
            patch("src.tasks.evaluation.TaskManager"),
            patch("src.tasks.evaluation.get_db_session", return_value=db_session),
        ):
            first_result = run_evaluation_task(evaluation_id)

        ev = _reload(db_session, Evaluation, evaluation_id)
        assert ev.status == "paused"
        assert first_result["status"] == "paused"
        first_done = ev.completed_count
        first_spent = ev.spent_usd
        assert first_done < total_units
        assert len(integration_harness.execute_calls) == 1  # 仅首单元真实执行

        # 提高预算，使 resume 后剩余单元不再触顶
        ev.budget_cap_usd = 10.0
        db_session.commit()

        # 第二次执行：resume（TaskService 保留 terminal 单元，只跑剩余 queued 单元）
        with (
            patch("src.tasks.evaluation.TaskManager"),
            patch("src.tasks.evaluation.get_db_session", return_value=db_session),
        ):
            second_result = run_evaluation_task(evaluation_id)

        ev = _reload(db_session, Evaluation, evaluation_id)
        # 终态：正常路径应为 completed
        assert ev.status in ("completed", "failed")
        assert second_result["status"] == "completed"
        # 计数覆盖全部单元（基于 record.units 全量重算，不重置）
        assert ev.completed_count + ev.failed_count == total_units
        assert ev.completed_count >= first_done
        # 无重复行：每单元恰好一行 EvaluationResult（upsert 幂等）
        assert db_session.query(EvaluationResult).count() == total_units
        # spent_usd 续增不重置
        assert ev.spent_usd > first_spent
        # resume 未重跑已完成单元：每单元经 harness 恰好真实执行一次
        calls = integration_harness.execute_calls
        assert len(calls) == len(set(calls)) == total_units
        assert set(calls) == {("vanilla", "p1"), ("vanilla", "p2")}

    def test_run_evaluation_task_missing_problem_fails_only_that_unit(
        self, db_session, integration_harness, auth_ok
    ):
        """部分题目缺失（Design §8 #4）+ 聚合口径（§8 #10）：缺失单元 failed，其余继续。

        评估声明 2 道题但只 seed 1 道：p_missing 经 ``_resolve_execution_context``
        进入 ``missing_problems``，worker 执行时抛 ValueError → TaskService 标该单元
        failed；p_exist 单元照常 success。执行不整体中止（其余单元照跑、结果全部落库），
        终态因 TaskService 的「非全部 completed 即 failed」口径而为 failed。
        """
        evaluation_id = _seed_evaluation(
            db_session,
            problem_ids=["p_exist", "p_missing"],
            strategy_names=["vanilla"],
            seed_problem_ids=["p_exist"],  # p_missing 不在题库（模拟查不到）
        )
        total_units = 2  # 1 策略 × 2 题目
        with (
            patch("src.tasks.evaluation.TaskManager"),
            patch("src.tasks.evaluation.get_db_session", return_value=db_session),
        ):
            result = run_evaluation_task(evaluation_id)

        ev = _reload(db_session, Evaluation, evaluation_id)
        # 聚合口径：completed + failed == 单元总数，不因部分失败而丢计数
        assert ev.completed_count == 1
        assert ev.failed_count == 1
        assert ev.completed_count + ev.failed_count == total_units
        # 每单元一行：缺失单元也落库并标 failed（不静默跳过）
        rows = db_session.query(EvaluationResult).all()
        assert len(rows) == total_units
        missing_row = next(r for r in rows if r.problem_id == "p_missing")
        ok_row = next(r for r in rows if r.problem_id == "p_exist")
        assert missing_row.status == "failed"
        assert "not found" in (missing_row.error_message or "")
        assert ok_row.status == "success"
        # 不整体中止：存在题目的单元仍然真实执行，且缺失单元不会阻断调度
        assert integration_harness.execute_calls == [("vanilla", "p_exist")]
        # 评估终态：TaskService 把「有单元未 completed」的 run 定为 failed（而非中止），
        # 因此部分题目缺失的评估以 failed 收尾，但已完成单元的计数与结果行全部保留。
        assert ev.status == "failed"
        assert result["status"] == "failed"
        assert result["completed_units"] == total_units
        assert result["total_units"] == total_units

    def test_run_evaluation_task_records_percentage_and_current_step(
        self, integration_harness, auth_ok, monkeypatch, tmp_path
    ):
        """单元开始前写入百分比和当前步骤，执行中可从任务记录读到。"""
        db_file = tmp_path / "progress.sqlite3"
        engine = create_engine(f"sqlite:///{db_file}")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, expire_on_commit=False)()
        evaluation_id = _seed_evaluation(
            db,
            problem_ids=["p1", "p2"],
            strategy_names=["vanilla"],
        )
        for row in db.query(ORMProblem).all():
            row.description = "hidden problem body that must stay out of the step"
        db.commit()

        seen: list[dict] = []
        metas: list[dict] = []
        reader = sessionmaker(bind=create_engine(f"sqlite:///{db_file}"))

        def fake_execute(self, strategy_config, problem, strategy, sandbox):
            other = reader()
            try:
                task = other.query(AsyncTask).filter(AsyncTask.entity_id == evaluation_id).one()
                seen.append(dict(task.progress))
            finally:
                other.close()
            integration_harness.execute_calls.append((strategy_config.name, problem.problem_id))
            return ExecutionResult(
                problem_id=problem.problem_id,
                strategy=strategy_config.name,
                generated_code="def solution(**kw):\n    return 1",
                status="success",
                total_tokens=10,
                execution_time_seconds=0.5,
                difficulty="easy",
            )

        def fake_update_state(*_args, **kwargs):
            meta = kwargs.get("meta")
            if isinstance(meta, dict):
                metas.append(dict(meta))

        monkeypatch.setattr(AlgorithmHarness, "_execute_problem", fake_execute)
        monkeypatch.setattr(run_evaluation_task, "update_state", fake_update_state)
        with patch("src.tasks.evaluation.get_db_session", return_value=db):
            run_evaluation_task(evaluation_id)

        assert [item["current_step"] for item in seen] == ["vanilla/p1", "vanilla/p2"]
        assert seen[0]["percentage"] == 0
        assert seen[1]["percentage"] == 50
        assert all(0 <= item["percentage"] <= 100 for item in seen)
        assert all("hidden problem body" not in item["current_step"] for item in seen)
        assert metas[0]["percentage"] == 0
        assert metas[0]["current_step"] == "vanilla/p1"
        db.close()

    def test_run_evaluation_task_pause_keeps_progress(
        self, integration_harness, auth_ok, monkeypatch, tmp_path
    ):
        """暂停后任务保持 paused，且最后一次进度仍在。"""
        db_file = tmp_path / "pause-progress.sqlite3"
        engine = create_engine(f"sqlite:///{db_file}")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, expire_on_commit=False)()
        evaluation_id = _seed_evaluation(
            db,
            problem_ids=["p1", "p2"],
            strategy_names=["vanilla"],
        )
        ext = sessionmaker(bind=create_engine(f"sqlite:///{db_file}"))

        def fake_update_state(*_args, **_kwargs):
            other = ext()
            try:
                row = other.query(AsyncTask).filter(AsyncTask.entity_id == evaluation_id).one()
                if row.status == "running":
                    row.status = "paused"
                    other.commit()
            finally:
                other.close()

        monkeypatch.setattr(run_evaluation_task, "update_state", fake_update_state)
        with patch("src.tasks.evaluation.get_db_session", return_value=db):
            result = run_evaluation_task(evaluation_id)

        task = db.query(AsyncTask).filter(AsyncTask.entity_id == evaluation_id).one()
        assert result["status"] == "paused"
        assert task.status == "paused"
        assert task.progress["percentage"] == 0
        assert task.progress["current_step"] == "vanilla/p1"
        assert len(integration_harness.execute_calls) == 1
        db.close()

    def test_run_evaluation_task_detects_user_pause_cross_process(
        self, integration_harness, auth_ok, monkeypatch, tmp_path
    ):
        """I-1 回归：用户经另一进程/连接写 paused，worker session 必须重新读库检出。

        业务 session 配 expire_on_commit=False：identity map 缓存的 AsyncTask 实例不会
        被后续 commit 过期，故 should_pause 的普通 ``.first()`` 命中缓存、不重新 SELECT，
        另一连接（模拟 API 进程 pause_task）写入的 "paused" 对它不可见。本用例复刻该
        session 配置，用**独立 engine/连接**在首单元完成后把 AsyncTask 改成 paused，
        断言 should_pause 仍能跨连接检出、以 paused 收尾且仅首单元真实执行。

        修复前（should_pause 无 populate_existing）：任务看不到外部 paused 写入 →
        两单元全跑 → completed，本用例失败（RED）。
        修复后（should_pause 加 populate_existing()）：强制重读 → iter2 检出 paused →
        paused，仅首单元执行（GREEN）。
        """
        db_file = tmp_path / "app.db"
        task_engine = create_engine(f"sqlite:///{db_file}")
        Base.metadata.create_all(task_engine)
        # 复刻生产业务 session：expire_on_commit=False，让 identity map 保持陈旧。
        db = sessionmaker(bind=task_engine, expire_on_commit=False)()

        evaluation_id = _seed_evaluation(
            db,
            problem_ids=["p1", "p2"],
            strategy_names=["vanilla"],
        )
        # TaskManager 被替换后不会把任务写成 running。进度只在 running 时上报，
        # 这里直接把行标成 running，让跨连接暂停仍能挂在第一次进度上报上。
        task = db.query(AsyncTask).filter(AsyncTask.entity_id == evaluation_id).one()
        task.status = "running"
        db.commit()
        # 第二个 engine == 第二条独立连接，模拟「另一进程」的 DB 写入。
        ext_session_factory = sessionmaker(bind=create_engine(f"sqlite:///{db_file}"))

        written = {"done": False}

        def _write_pause() -> None:
            ext = ext_session_factory()
            try:
                row = ext.query(AsyncTask).filter(AsyncTask.entity_id == evaluation_id).first()
                row.status = "paused"
                ext.commit()
            finally:
                ext.close()
            written["done"] = True

        calls = {"n": 0}

        def fake_update_state(*_a, **_k):
            # 单元开始前的进度上报调用 update_state。此时该单元尚未执行，写入 paused
            # 后它仍会被提交；下一轮 should_pause 必须能跨连接看到，并不再开始后续单元。
            calls["n"] += 1
            if calls["n"] == 1:
                _write_pause()

        monkeypatch.setattr(run_evaluation_task, "update_state", fake_update_state)

        with (
            patch("src.tasks.evaluation.TaskManager"),
            patch("src.tasks.evaluation.get_db_session", return_value=db),
        ):
            result = run_evaluation_task(evaluation_id)

        assert written["done"], "外部 paused 写入未发生，测试无效"
        ev = _reload(db, Evaluation, evaluation_id)
        assert ev.status == "paused"
        assert result["status"] == "paused"
        # 严格在首单元边界停止：第二单元从未真实执行
        assert len(integration_harness.execute_calls) == 1
        db.close()

    def test_run_evaluation_task_invalid_row_reports_invalid_not_missing(
        self, db_session, integration_harness, auth_ok
    ):
        """I-6 集成：ORM 行存在但非法（ValidationError）→ 单元失败原因含 invalid/incomplete。

        修复前该单元的 error_message 恒为 “not found in problem store”（非法与缺失不分），
        使用户误以为需重复导入而不是修脏数据。修复后缺失原因随单元真实下传。
        """
        evaluation_id = _seed_evaluation(
            db_session,
            problem_ids=["p_exist", "p_bad"],
            strategy_names=["vanilla"],
            seed_problem_ids=["p_exist"],
        )
        # 额外 seed 一行“存在但非法”的 ORM Problem：description 短于 min_length=10
        # → _to_domain_problem 抛 ValidationError（非 row is None）。
        db_session.add(
            ORMProblem(
                id=str(uuid.uuid4()),
                problem_id="p_bad",
                title="Bad",
                description="",  # 非法：短于 domain description 的 min_length=10
                difficulty="easy",
                tags=[],
                constraints=None,
                test_cases=[{"input": {"x": 1}, "expected_output": 1}],
                source_platform=None,
                source_url=None,
            )
        )
        db_session.commit()

        with (
            patch("src.tasks.evaluation.TaskManager"),
            patch("src.tasks.evaluation.get_db_session", return_value=db_session),
        ):
            run_evaluation_task(evaluation_id)

        rows = {r.problem_id: r for r in db_session.query(EvaluationResult).all()}
        bad_row = rows["p_bad"]
        assert bad_row.status == "failed"
        assert "invalid/incomplete problem data" in (bad_row.error_message or "")
        assert "not found" not in (bad_row.error_message or "")
        # 合法且命中的题目照常成功（部分非法不阻断其余单元）
        assert rows["p_exist"].status == "success"

    def test_cancelled_evaluation_returns_without_execution(
        self, db_session, integration_harness, auth_ok
    ):
        """任务在启动前已是 cancelled 时，不解析执行、不跑单元。"""
        evaluation_id = _seed_evaluation(
            db_session,
            problem_ids=["p1", "p2"],
            strategy_names=["vanilla"],
        )
        task = db_session.query(AsyncTask).filter(AsyncTask.entity_id == evaluation_id).one()
        task.status = "cancelled"
        db_session.commit()

        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            result = run_evaluation_task(evaluation_id)

        evaluation = _reload(db_session, Evaluation, evaluation_id)
        assert result["status"] == "cancelled"
        assert result["completed_units"] == 0
        assert evaluation.status == "cancelled"
        assert integration_harness.execute_calls == []

    def test_cancel_during_run_stops_remaining_units(
        self, integration_harness, auth_ok, monkeypatch, tmp_path
    ):
        """运行中取消后不再派发剩余单元，收尾保持 cancelled。"""
        db_file = tmp_path / "cancel.sqlite3"
        engine = create_engine(f"sqlite:///{db_file}")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine, expire_on_commit=False)()
        evaluation_id = _seed_evaluation(
            db,
            problem_ids=["p1", "p2"],
            strategy_names=["vanilla"],
        )
        ext = sessionmaker(bind=create_engine(f"sqlite:///{db_file}"))

        def fake_update_state(*_args, **_kwargs):
            other = ext()
            try:
                row = other.query(AsyncTask).filter(AsyncTask.entity_id == evaluation_id).one()
                if row.status != "cancelled":
                    row.status = "cancelled"
                    other.commit()
                    TaskService(root=f"data/tasks/{evaluation_id}").request_cancel(
                        f"eval-{evaluation_id}"
                    )
            finally:
                other.close()

        monkeypatch.setattr(run_evaluation_task, "update_state", fake_update_state)
        with patch("src.tasks.evaluation.get_db_session", return_value=db):
            result = run_evaluation_task(evaluation_id)

        task = db.query(AsyncTask).filter(AsyncTask.entity_id == evaluation_id).one()
        evaluation = db.query(Evaluation).filter(Evaluation.id == evaluation_id).one()
        assert result["status"] == "cancelled"
        assert task.status == "cancelled"
        assert evaluation.status == "cancelled"
        assert len(integration_harness.execute_calls) < 2
        db.close()


class TestPersonalBudgetExecution:
    """Removing the owner filter or ignoring personal actions must break these tests."""

    @staticmethod
    def save_budget(db, *, owner="test_user", cap=0.01, action="pause", difficulty_caps=None):
        from api.db.models import Budget

        row = Budget(
            id=str(uuid.uuid4()),
            user_id=owner,
            global_cap_usd=cap,
            action=action,
            difficulty_caps=difficulty_caps,
        )
        db.add(row)
        db.commit()
        return row

    def test_execution_snapshot_uses_actual_difficulty_and_owner(self, db_session):
        from api.services.cost_service import CostService

        self.save_budget(db_session, cap=0.3, difficulty_caps={"easy": 0.2, "hard": 0.1})
        for owner, amount in [("test_user", 0.1), ("test_user", 0.2), ("other", 10)]:
            row = Evaluation(id=str(uuid.uuid4()), user_id=owner, spent_usd=amount)
            db_session.add(row)
            db_session.flush()
            db_session.add(
                EvaluationResult(
                    id=str(uuid.uuid4()),
                    evaluation_id=row.id,
                    problem_id="p",
                    strategy_name="vanilla",
                    status="success",
                    metrics={"difficulty": "easy", "cost_usd": amount},
                )
            )
        db_session.commit()
        snapshot = CostService.execution_budget(db_session, "test_user")
        assert snapshot == {
            "global_cap_usd": 0.3,
            "used_usd": Decimal("0.3"),
            "known_cost_usd": 0.3,
            "cost_complete": True,
            "unknown_cost_count": 0,
            "unknown_reasons": {},
            "action": "pause",
            "global_reached": True,
            "exhausted_difficulties": ["easy"],
        }
        assert CostService.execution_budget(db_session, "other") is None

    @pytest.mark.parametrize(
        "action,want_status,want_calls",
        [
            ("pause", "paused", [("chain_of_thought", "p1")]),
            ("downgrade", "completed", [("chain_of_thought", "p1"), ("vanilla", "p2")]),
        ],
    )
    def test_personal_budget_controls_actual_dispatch(
        self, db_session, integration_harness, auth_ok, action, want_status, want_calls
    ):
        evaluation_id = _seed_evaluation(
            db_session, problem_ids=["p1", "p2"], strategy_names=["chain_of_thought"]
        )
        self.save_budget(db_session, action=action)
        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            result = run_evaluation_task(evaluation_id)
        assert result["status"] == want_status
        assert integration_harness.execute_calls == want_calls
        rows = db_session.query(EvaluationResult).filter_by(evaluation_id=evaluation_id).all()
        if action == "downgrade":
            second = next(row for row in rows if row.problem_id == "p2")
            assert second.strategy_name == "chain_of_thought"
            assert second.metrics["executed_strategy"] == "vanilla"
            assert second.metrics["cost_downgraded"] is True
        else:
            assert len(rows) == 1

    def test_resume_rechecks_updated_budget_without_rebilling(
        self, db_session, integration_harness, auth_ok
    ):
        evaluation_id = _seed_evaluation(
            db_session, problem_ids=["p1", "p2"], strategy_names=["vanilla"]
        )
        budget = self.save_budget(db_session)
        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            assert run_evaluation_task(evaluation_id)["status"] == "paused"
            assert run_evaluation_task(evaluation_id)["status"] == "paused"
            budget.global_cap_usd = 1
            db_session.merge(budget)
            db_session.commit()
            assert run_evaluation_task(evaluation_id)["status"] == "completed"
        assert integration_harness.execute_calls == [("vanilla", "p1"), ("vanilla", "p2")]
        assert db_session.get(Evaluation, evaluation_id).spent_usd == pytest.approx(0.02)

    @pytest.mark.parametrize("owner", ["test_user", "other"])
    def test_task_cap_overrides_downgrade(self, db_session, integration_harness, auth_ok, owner):
        evaluation_id = _seed_evaluation(
            db_session,
            problem_ids=["p1", "p2"],
            strategy_names=["chain_of_thought"],
            budget_cap_usd=0.01,
        )
        self.save_budget(db_session, owner=owner, action="downgrade")
        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            assert run_evaluation_task(evaluation_id)["status"] == "paused"
        assert integration_harness.execute_calls == [("chain_of_thought", "p1")]

    @pytest.mark.parametrize(
        "action,want_status,want_calls",
        [
            ("pause", "paused", [("chain_of_thought", "p1"), ("chain_of_thought", "p2")]),
            (
                "downgrade",
                "completed",
                [("chain_of_thought", "p1"), ("chain_of_thought", "p2"), ("vanilla", "p3")],
            ),
        ],
    )
    def test_difficulty_cap_only_affects_matching_units(
        self, db_session, integration_harness, auth_ok, action, want_status, want_calls
    ):
        evaluation_id = _seed_evaluation(
            db_session, problem_ids=["p1", "p2", "p3"], strategy_names=["chain_of_thought"]
        )
        db_session.query(ORMProblem).filter_by(problem_id="p2").update({"difficulty": "hard"})
        db_session.commit()
        self.save_budget(db_session, cap=None, action=action, difficulty_caps={"easy": 0.01})
        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            assert run_evaluation_task(evaluation_id)["status"] == want_status
        assert integration_harness.execute_calls == want_calls

    def test_exhausted_history_stops_before_first_call(
        self, db_session, integration_harness, auth_ok
    ):
        evaluation_id = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
        db_session.add(Evaluation(id="history", user_id="test_user", spent_usd=0.1))
        db_session.commit()
        self.save_budget(db_session, cap=0.1)
        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            assert run_evaluation_task(evaluation_id)["status"] == "paused"
        assert integration_harness.execute_calls == []
        assert db_session.query(EvaluationResult).count() == 0

    def test_other_user_budget_and_spend_do_not_affect_execution(
        self, db_session, integration_harness, auth_ok
    ):
        evaluation_id = _seed_evaluation(
            db_session, problem_ids=["p1", "p2"], strategy_names=["chain_of_thought"]
        )
        self.save_budget(db_session, owner="other")
        db_session.add(Evaluation(id="other-history", user_id="other", spent_usd=100))
        db_session.commit()
        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            assert run_evaluation_task(evaluation_id)["status"] == "completed"
        assert integration_harness.execute_calls == [
            ("chain_of_thought", "p1"),
            ("chain_of_thought", "p2"),
        ]

    def test_multiple_strategies_keep_distinct_results_after_downgrade(
        self, db_session, integration_harness, auth_ok
    ):
        evaluation_id = _seed_evaluation(
            db_session,
            problem_ids=["p1", "p2"],
            strategy_names=["chain_of_thought", "multi_round_feedback"],
        )
        self.save_budget(db_session, action="downgrade")
        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            assert run_evaluation_task(evaluation_id)["status"] == "completed"
        assert integration_harness.execute_calls == [
            ("chain_of_thought", "p1"),
            ("vanilla", "p2"),
            ("vanilla", "p1"),
            ("vanilla", "p2"),
        ]
        rows = db_session.query(EvaluationResult).filter_by(evaluation_id=evaluation_id).all()
        assert len(rows) == 4
        assert {(row.problem_id, row.strategy_name) for row in rows} == {
            ("p1", "chain_of_thought"),
            ("p2", "chain_of_thought"),
            ("p1", "multi_round_feedback"),
            ("p2", "multi_round_feedback"),
        }

    def test_benchmark_history_counts_only_completed_owned_runs(self, db_session):
        from api.db.models import BenchmarkRun, BenchmarkSuite
        from api.services.cost_service import CostService

        self.save_budget(db_session, cap=0.5)
        db_session.add(BenchmarkSuite(id="suite", user_id="test_user", name="suite"))
        db_session.flush()
        for identity, owner, status, cost in [
            ("a", "test_user", "completed", 0.5),
            ("b", "test_user", "running", 100),
            ("c", "other", "completed", 100),
        ]:
            db_session.add(
                BenchmarkRun(
                    id=identity,
                    suite_id="suite",
                    user_id=owner,
                    status=status,
                    model="m",
                    cost_usd=cost,
                )
            )
        db_session.commit()
        assert CostService.execution_budget(db_session, "test_user")["global_reached"] is True
        db_session.query(BenchmarkRun).filter_by(id="a").update({"cost_usd": 0.4})
        db_session.commit()
        assert CostService.execution_budget(db_session, "test_user")["global_reached"] is False

    def test_decimal_boundary_does_not_dispatch_an_extra_unit(
        self, db_session, integration_harness, auth_ok
    ):
        evaluation_id = _seed_evaluation(
            db_session, problem_ids=[f"p{i}" for i in range(12)], strategy_names=["vanilla"]
        )
        self.save_budget(db_session, cap=0.1)
        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            assert run_evaluation_task(evaluation_id)["status"] == "paused"
        assert len(integration_harness.execute_calls) == 10
        assert db_session.get(Evaluation, evaluation_id).spent_usd == 0.1

    def test_manual_pause_wins_over_personal_downgrade(
        self, db_session, integration_harness, auth_ok, monkeypatch
    ):
        evaluation_id = _seed_evaluation(
            db_session, problem_ids=["p1", "p2"], strategy_names=["chain_of_thought"]
        )
        self.save_budget(db_session, action="downgrade")

        def pause_after_first(*_args, **kwargs):
            if kwargs.get("meta", {}).get("current") == 1:
                task = db_session.get(
                    AsyncTask, db_session.get(Evaluation, evaluation_id).async_task_id
                )
                task.status = "paused"
                db_session.commit()

        monkeypatch.setattr(run_evaluation_task, "update_state", pause_after_first)
        with patch("src.tasks.evaluation.get_db_session", return_value=db_session):
            assert run_evaluation_task(evaluation_id)["status"] == "paused"
        assert integration_harness.execute_calls == [("chain_of_thought", "p1")]


@pytest.mark.parametrize("unit_price,expected_status", [(0.1, "paused"), (0.0, "completed")])
def test_web_pricing_drives_real_cost_and_budget(
    db_session, auth_ok, monkeypatch, tmp_path, unit_price, expected_status
):
    """Use Web writes, real clients/traces/cost settlement and task budget boundaries."""
    from types import SimpleNamespace

    from api.services.cost_service import CostService
    from src.sandbox_executor import SandboxExecutor

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(SandboxExecutor, "health_check", lambda self: (True, "ok"))
    monkeypatch.setattr(run_evaluation_task, "update_state", lambda *a, **k: None)

    # No code means no sandbox execution; the provider call still incurs token cost.
    def provider(**kwargs):
        return SimpleNamespace(
            model="provider-canonical-model",
            choices=[
                SimpleNamespace(message=SimpleNamespace(content="No code"), finish_reason="stop")
            ],
            usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=1000, total_tokens=2000),
        )

    sdk = AsyncMock()
    sdk.__aenter__.return_value = sdk
    sdk.chat.completions.create = AsyncMock(side_effect=provider)
    monkeypatch.setattr("src.llm_client.AsyncOpenAI", lambda **kwargs: sdk)
    monkeypatch.setattr("src.tasks.evaluation.get_db_session", lambda: db_session)
    # CostService uses the very same database as the evaluation worker.
    service = CostService.__new__(CostService)
    service._session = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)

    def request(value):
        return SimpleNamespace(prompt_per_1k=value, completion_per_1k=value)

    service.set_pricing_override("test-model", request(0.01), "editor")
    service.set_pricing_override("test-model", request(unit_price), "editor")
    evaluation_id = _seed_evaluation(
        db_session, problem_ids=["p1", "p2"], strategy_names=["vanilla"], budget_cap_usd=0.15
    )
    result = run_evaluation_task.run(evaluation_id)
    ev = _reload(db_session, Evaluation, evaluation_id)
    assert result["status"] == ev.status == expected_status
    count = 1 if expected_status == "paused" else 2
    assert ev.completed_count == count
    assert ev.spent_usd == pytest.approx(count * unit_price * 2)
    rows = db_session.query(EvaluationResult).filter_by(evaluation_id=evaluation_id).all()
    assert len(rows) == count
    assert all(row.metrics["cost_unknown"] is False for row in rows)

    if expected_status == "paused":
        # Resume refreshes the snapshot and preserves the already settled first unit.
        service.set_pricing_override("test-model", request(0.02), "editor")
        ev.budget_cap_usd = 1.0
        db_session.get(AsyncTask, ev.async_task_id).status = "running"
        db_session.commit()
        result = run_evaluation_task.run(evaluation_id)
        ev = _reload(db_session, Evaluation, evaluation_id)
        assert result["status"] == "completed"
        assert ev.completed_count == 2
        assert ev.spent_usd == pytest.approx(0.24)


def test_web_pricing_snapshot_shared_by_all_and_late_runtimes(db_session, auth_ok, monkeypatch):
    from types import SimpleNamespace

    from api.services.cost_service import CostService
    from src.models import StrategyConfig
    from src.sandbox_executor import SandboxExecutor
    from src.tasks.evaluation import _build_harness, _resolve_execution_context

    monkeypatch.setattr(SandboxExecutor, "health_check", lambda self: (True, "ok"))
    monkeypatch.setattr("src.llm_client.AsyncOpenAI", lambda **kwargs: Mock())
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    service = CostService.__new__(CostService)
    service._session = factory
    request = SimpleNamespace(prompt_per_1k=0.03, completion_per_1k=0.07)
    service.set_pricing_override("test-model", request, "editor")
    evaluation_id = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
    ev = db_session.get(Evaluation, evaluation_id)
    ctx = _resolve_execution_context(ev, factory)
    request.prompt_per_1k = 0.99
    service.set_pricing_override("test-model", request, "editor")
    harness, _, runtimes = _build_harness(ctx, ["vanilla", "chain_of_thought"])
    runtimes["late"] = harness._prepare_strategy_runtime(StrategyConfig(name="vanilla"))
    for strategy, _ in runtimes.values():
        info = strategy.llm_client.pricing_manager.get_pricing("test-model")
        assert info.source == "override"
        assert info.prompt_price == 0.03
        assert info.as_of
    fresh = _resolve_execution_context(ev, factory)
    assert fresh.pricing_manager.get_pricing("test-model").prompt_price == 0.99
    pm = ctx.pricing_manager
    pm.custom_pricing["test-model"] = {"prompt": 100, "completion": 100}
    assert pm.get_pricing("test-model").prompt_price == 0.03
    assert pm.get_pricing("test-model-other").source == "custom"
    assert pm.get_pricing("gpt-4").source == "builtin"
    assert pm.get_pricing("unknown-model").pricing_known is False


@pytest.mark.parametrize("usage_missing", [False, True])
@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_web_pricing_reprices_cache_without_changing_history(monkeypatch, usage_missing, provider):
    from src.llm_client import LLMClient
    from src.models import LLMResponse, TokenUsage
    from src.utils.pricing import PricingInfo

    monkeypatch.setattr("src.llm_client.OpenAI", lambda **kwargs: Mock())
    monkeypatch.setattr("src.llm_client.Anthropic", lambda **kwargs: Mock())
    client = LLMClient(LLMConfig(provider=provider, api_key="test", model="alias"))
    client.pricing_manager.overrides["alias"] = PricingInfo("alias", 0.1, 0.2, "override")
    cached = LLMResponse(
        text="cached",
        model="canonical",
        usage_missing=usage_missing,
        usage=TokenUsage(prompt_tokens=1000, completion_tokens=1000, total_tokens=2000),
        pricing_metadata={"source": "builtin", "total_cost": 99, "usage_known": not usage_missing},
    )
    client.cache.get = Mock(return_value=cached)
    response = client.generate("prompt")
    assert response.pricing_metadata["source"] == "override"
    assert response.pricing_metadata["total_cost"] == (
        None if usage_missing else pytest.approx(0.3)
    )
    assert response.pricing_metadata["usage_known"] is not usage_missing
    assert cached.pricing_metadata["total_cost"] == 99
    assert response.model == "canonical"
    assert response.pricing_metadata["model"] == response.model


def test_personal_snapshot_survives_pause_and_source_removal(
    db_session, integration_harness, auth_ok
):
    """Resume must execute frozen private versions for every strategy, including empty tags."""
    evaluation_id = _seed_evaluation(
        db_session,
        problem_ids=["p1", "p2"],
        strategy_names=["vanilla", "retry"],
        budget_cap_usd=0.01,
    )
    private = [
        DomainProblem(
            problem_id=pid,
            title=pid,
            description="Return the input unchanged.",
            difficulty="hard",
            tags=["graph"] if pid == "p1" else [],
            source_platform="leetcode",
            source_problem_id="42",
            source_metadata={"batch": "original"},
            test_cases=[{"input": {"x": 1}, "expected_output": 1}],
        ).model_dump(mode="json")
        for pid in ["p1", "p2"]
    ]
    with (
        patch("api.files.store.FileStore.dataset", return_value=private),
        patch("src.tasks.evaluation.get_db_session", return_value=db_session),
        patch.object(db_session, "close"),
    ):
        first = run_evaluation_task.run(evaluation_id)
    assert first["status"] == "paused"
    checkpoint = TaskService(root=f"data/tasks/{evaluation_id}").get(f"eval-{evaluation_id}")
    assert checkpoint.units[-1].problem_snapshot["problem"]["tags"] == []
    ev = db_session.get(Evaluation, evaluation_id)
    ev.budget_cap_usd = None
    db_session.commit()
    with (
        patch("src.tasks.evaluation.get_db_session", return_value=db_session),
        patch.object(db_session, "close"),
    ):
        assert run_evaluation_task.run(evaluation_id)["status"] == "completed"
    rows = db_session.query(EvaluationResult).filter_by(evaluation_id=evaluation_id).all()
    assert len(rows) == 4
    for row in rows:
        snapshot = row.metrics["problem_snapshot"]
        assert snapshot["tags"] == (["graph"] if row.problem_id == "p1" else [])
        assert snapshot["difficulty"] == "hard"
        assert snapshot["origin"] == "personal"
        assert snapshot["source_metadata"] == {"batch": "original"}
    assert db_session.query(ORMProblem).filter_by(problem_id="p1").one().tags == ["array"]


def test_failed_unit_preserves_snapshot_on_repeated_writes(db_session):
    """Exceptions before an ExecutionResult still retain frozen metadata on upsert."""
    from src.tasks.evaluation import _record_unit_result

    evaluation_id = _seed_evaluation(
        db_session, problem_ids=["missing"], strategy_names=["vanilla"], seed_problem_ids=[]
    )
    ev = db_session.get(Evaluation, evaluation_id)
    unit = TaskUnit(
        unit_id="failed",
        strategy="vanilla",
        problem_id="missing",
        status="failed",
        error="missing problem",
        problem_snapshot={"schema_version": 1, "origin": "unavailable", "problem": None},
    )
    _record_unit_result(db_session, ev, unit)
    db_session.commit()
    first = db_session.query(EvaluationResult).filter_by(evaluation_id=evaluation_id).one()
    assert first.metrics["problem_snapshot"]["tags"] == []
    assert first.metrics["problem_snapshot"]["difficulty"] is None
    unit.problem_snapshot = {
        "schema_version": 1,
        "origin": "public",
        "problem": {"tags": ["array"], "difficulty": "easy"},
    }
    _record_unit_result(db_session, ev, unit)
    db_session.commit()
    rows = db_session.query(EvaluationResult).filter_by(evaluation_id=evaluation_id).all()
    assert len(rows) == 1
    assert rows[0].metrics["problem_snapshot"]["origin"] == "unavailable"
    assert rows[0].metrics["problem_snapshot"]["tags"] == []


@pytest.mark.parametrize(
    "action,want_status,want_calls",
    [
        ("pause", "paused", [("chain_of_thought", "p1")]),
        ("downgrade", "completed", [("chain_of_thought", "p1"), ("vanilla", "p2")]),
    ],
)
def test_resume_budget_uses_frozen_difficulty(
    db_session, integration_harness, auth_ok, action, want_status, want_calls
):
    """Changing source difficulty during a pause cannot bypass the frozen difficulty budget."""
    evaluation_id = _seed_evaluation(
        db_session,
        problem_ids=["p1", "p2"],
        strategy_names=["chain_of_thought"],
        budget_cap_usd=0.01,
    )
    db_session.query(ORMProblem).update({"difficulty": "hard"})
    db_session.commit()
    with (
        patch("src.tasks.evaluation.get_db_session", return_value=db_session),
        patch.object(db_session, "close"),
    ):
        assert run_evaluation_task.run(evaluation_id)["status"] == "paused"
    db_session.get(Evaluation, evaluation_id).budget_cap_usd = None
    db_session.query(ORMProblem).update({"difficulty": "easy"})
    TestPersonalBudgetExecution.save_budget(
        db_session, cap=None, action=action, difficulty_caps={"hard": 0.01}
    )
    db_session.commit()
    with (
        patch("src.tasks.evaluation.get_db_session", return_value=db_session),
        patch.object(db_session, "close"),
    ):
        assert run_evaluation_task.run(evaluation_id)["status"] == want_status
    assert integration_harness.execute_calls == want_calls


@pytest.mark.parametrize(
    "outcome,attempts", [("slow", 1), ("timeout", 3), ("rate_limit", 3), ("auth", 1)]
)
def test_web_generation_provider_attempts(db_session, auth_ok, monkeypatch, outcome, attempts):
    from types import SimpleNamespace

    from src.llm_client import LLMClient
    from src.tasks.evaluation import _resolve_execution_context

    class ProviderError(Exception):
        def __init__(self, status_code):
            self.status_code = status_code

    now = 0.0
    timeouts = []

    def advance(seconds):
        nonlocal now
        now += seconds

    def provider(**kwargs):
        timeout = kwargs["timeout"]
        timeouts.append(timeout)
        if outcome in {"slow", "timeout"}:
            if outcome == "timeout" or timeout < 6:
                advance(timeout)
                raise TimeoutError("Request timed out")
            advance(6)
            return {"choices": [{"message": {"content": "answer"}}]}
        raise ProviderError(429 if outcome == "rate_limit" else 401)

    monkeypatch.setattr(
        "src.llm_client.time",
        SimpleNamespace(
            monotonic=lambda: now, perf_counter=lambda: now, time=lambda: now, sleep=advance
        ),
    )
    sdk = AsyncMock()
    sdk.__aenter__.return_value = sdk
    sdk.chat.completions.create = AsyncMock(side_effect=provider)
    monkeypatch.setattr("src.llm_client.AsyncOpenAI", lambda **kwargs: sdk)
    evaluation_id = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
    evaluation = db_session.get(Evaluation, evaluation_id)
    evaluation.generation_timeout_seconds = 12
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    config = _resolve_execution_context(evaluation, factory).llm_config
    client = LLMClient(config)

    if outcome == "slow":
        assert client.generate("prompt").text == "answer"
    else:
        with pytest.raises(RuntimeError):
            client.generate("prompt")
    assert len(timeouts) == attempts
    assert timeouts[0] == 12
    if outcome == "timeout":
        assert timeouts == [12, 12, 10.5]
        assert now == 36


@pytest.mark.parametrize("unknown", ["missing_usage", "timeout"])
def test_capped_web_generation_stops_after_unaccountable_attempt(
    tmp_path, auth_ok, monkeypatch, unknown
):
    from types import SimpleNamespace

    from api.db.engine import make_engine
    from src.sandbox_executor import SandboxExecutor

    monkeypatch.chdir(tmp_path)
    auth_ok.model = "gpt-4o"
    engine = make_engine(f"sqlite:///{tmp_path / 'unknown-budget.sqlite3'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        evaluation_id = _seed_evaluation(
            db, problem_ids=["p1", "p2"], strategy_names=["self_consistency"], budget_cap_usd=1
        )

    def provider(**_kwargs):
        if unknown == "timeout":
            raise TimeoutError("Request timed out")
        return SimpleNamespace(
            model=auth_ok.model,
            choices=[
                SimpleNamespace(message=SimpleNamespace(content="No code"), finish_reason="stop")
            ],
            usage=None,
        )

    sdk = AsyncMock()
    sdk.__aenter__.return_value = sdk
    sdk.chat.completions.create = AsyncMock(side_effect=provider)
    monkeypatch.setattr("src.llm_client.AsyncOpenAI", lambda **kwargs: sdk)
    monkeypatch.setattr("src.tasks.evaluation.get_db_session", factory)
    monkeypatch.setattr(SandboxExecutor, "health_check", lambda self: (True, "ok"))
    monkeypatch.setattr(run_evaluation_task, "update_state", lambda *args, **kwargs: None)

    assert run_evaluation_task.run(evaluation_id)["status"] == "paused"
    assert sdk.chat.completions.create.call_count == 1
    with factory() as db:
        row = db.query(EvaluationResult).filter_by(evaluation_id=evaluation_id).one()
        assert row.metrics["cost_unknown"] is True
        assert row.metrics["cost_known"] is False
        assert row.metrics["cost_usd"] == 0


@pytest.mark.parametrize("change", ["budget", "cancelled"])
def test_web_generation_rechecks_admission_before_retry(tmp_path, auth_ok, monkeypatch, change):
    from api.db.engine import make_engine
    from src.sandbox_executor import SandboxExecutor

    engine = make_engine(f"sqlite:///{tmp_path / 'retry-budget.sqlite3'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        evaluation_id = _seed_evaluation(db, problem_ids=["p1"], strategy_names=["vanilla"])

    def provider(**_kwargs):
        # Another session can change the budget while the request is in flight.
        with factory() as db, db.begin():
            evaluation = db.get(Evaluation, evaluation_id)
            if change == "budget":
                evaluation.budget_cap_usd = 0
            else:
                db.get(AsyncTask, evaluation.async_task_id).status = "cancelled"
        raise TimeoutError("Request timed out")

    sdk = AsyncMock()
    sdk.__aenter__.return_value = sdk
    sdk.chat.completions.create = AsyncMock(side_effect=provider)
    monkeypatch.setattr("src.llm_client.AsyncOpenAI", lambda **kwargs: sdk)
    monkeypatch.setattr("src.tasks.evaluation.get_db_session", factory)
    monkeypatch.setattr(SandboxExecutor, "health_check", lambda self: (True, "ok"))
    monkeypatch.setattr(run_evaluation_task, "update_state", lambda *args, **kwargs: None)

    run_evaluation_task.run(evaluation_id)

    assert sdk.chat.completions.create.call_count == 1
    with factory() as db:
        row = db.query(EvaluationResult).filter_by(evaluation_id=evaluation_id).one()
        assert row.status == ("budget_exhausted" if change == "budget" else "failed")
        assert row.metrics["cost_unknown"] is True


def test_web_generation_cancels_slow_sdk_response(db_session, auth_ok, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from src.llm_client import LLMClient
    from src.tasks.evaluation import _resolve_execution_context

    cancelled = []

    class SlowProvider:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def create(self, **_kwargs):
            try:
                await asyncio.sleep(10)
            finally:
                cancelled.append(True)

    sdk = SlowProvider()
    sdk.chat = SimpleNamespace(completions=sdk)
    monkeypatch.setattr("src.llm_client.AsyncOpenAI", lambda **kwargs: sdk)
    evaluation_id = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
    evaluation = db_session.get(Evaluation, evaluation_id)
    evaluation.generation_timeout_seconds = 1
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    config = _resolve_execution_context(evaluation, factory).llm_config
    config.retry_max_attempts = 1
    with pytest.raises(RuntimeError, match=r"\[timeout\]"):
        LLMClient(config).generate("prompt")
    assert cancelled == [True]


def _execute_for_reuse(db, evaluation_id):
    with patch("src.tasks.evaluation.get_db_session", return_value=db):
        return run_evaluation_task.run(evaluation_id)


def _new_reuse_evaluation(db, *, problem_ids, strategies=None, owner="test_user", budget=None):
    from api.services.evaluation_reuse import build_plan, reuse_summary

    eid = _seed_evaluation(
        db,
        problem_ids=problem_ids,
        strategy_names=strategies or ["vanilla"],
        seed_problem_ids=[],
        budget_cap_usd=budget,
    )
    evaluation = db.get(Evaluation, eid)
    evaluation.user_id = owner
    db.get(AsyncTask, evaluation.async_task_id).user_id = owner
    evaluation.reuse_history = True
    evaluation.reuse_plan = build_plan(evaluation, sessionmaker(bind=db.get_bind()))
    evaluation.reused_units = reuse_summary(evaluation.reuse_plan)["reused_units"]
    db.commit()
    return eid


def test_web_incremental_mixed_units_and_immutable_source(db_session, integration_harness):
    from api.services.evaluation_results_service import _problem_item
    from api.services.evaluation_reuse import public_preview

    source = _seed_evaluation(
        db_session, problem_ids=["p1", "p2"], strategy_names=["vanilla", "chain_of_thought"]
    )
    _execute_for_reuse(db_session, source)
    db_session.query(ORMProblem).filter_by(problem_id="p2").one().description = "Changed problem"
    _seed_problem(db_session, "p3")
    db_session.commit()
    target = _new_reuse_evaluation(
        db_session, problem_ids=["p1", "p2", "p3"], strategies=["vanilla", "chain_of_thought"]
    )
    ev = db_session.get(Evaluation, target)
    preview = public_preview(ev.reuse_plan)
    assert (preview["total_units"], preview["reused_units"], preview["new_units"]) == (6, 2, 4)
    assert "hidden_test_cases" not in str(preview)
    assert "api_key" not in ev.reuse_plan["llm"]
    # Both current problem contents and original result rows can disappear.
    db_session.query(ORMProblem).filter_by(problem_id="p1").one().description = "Later edit"
    db_session.query(EvaluationResult).filter_by(evaluation_id=source).delete()
    db_session.delete(db_session.get(Evaluation, source))
    db_session.commit()
    integration_harness.execute_calls.clear()
    result = _execute_for_reuse(db_session, target)
    assert result["status"] == "completed"
    assert set(integration_harness.execute_calls) == {
        (s, p) for s in ["vanilla", "chain_of_thought"] for p in ["p2", "p3"]
    }
    ev = _reload(db_session, Evaluation, target)
    assert ev.completed_count == 6
    assert ev.spent_usd == pytest.approx(4 * integration_harness.cost)
    rows = db_session.query(EvaluationResult).filter_by(evaluation_id=target).all()
    assert len(rows) == 6
    for row in rows:
        if row.problem_id == "p1":
            assert row.metrics["reuse_source"]["evaluation_id"] == source
            assert row.metrics["cost_usd"] == integration_harness.cost
            assert row.metrics["new_cost_usd"] == 0
            assert row.execution_payload["source"] == "reused"
            assert row.execution_payload["metadata"]["reuse_source"]["evaluation_id"] == source
            assert _problem_item(row)["reused"] is True


def test_web_incremental_all_reused_zero_budget_no_runtime(
    db_session, integration_harness, monkeypatch
):
    source = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
    _execute_for_reuse(db_session, source)
    target = _new_reuse_evaluation(db_session, problem_ids=["p1"], budget=0)
    integration_harness.execute_calls.clear()
    monkeypatch.setattr(
        "src.tasks.evaluation._build_harness", Mock(side_effect=AssertionError("No runtime needed"))
    )
    monkeypatch.setattr(
        "src.tasks.evaluation.PricingManager.get_pricing",
        Mock(return_value=Mock(pricing_known=False)),
    )
    result = _execute_for_reuse(db_session, target)
    assert result["status"] == "completed"
    assert result["completed_units"] == result["total_units"] == 1
    ev = _reload(db_session, Evaluation, target)
    assert ev.spent_usd == 0
    assert integration_harness.execute_calls == []


@pytest.mark.parametrize(
    "invalid",
    ["owner", "cancelled", "fingerprint", "unexecuted", "model", "timeout", "test", "strategy"],
)
def test_web_incremental_incompatible_history_runs(db_session, integration_harness, invalid):
    source = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
    _execute_for_reuse(db_session, source)
    ev = db_session.get(Evaluation, source)
    row = db_session.query(EvaluationResult).filter_by(evaluation_id=source).one()
    if invalid == "owner":
        ev.user_id = "other-owner"
    if invalid == "cancelled":
        ev.status = "cancelled"
    if invalid == "fingerprint":
        row.metrics = {k: v for k, v in row.metrics.items() if k != "execution_fingerprint"}
    if invalid == "unexecuted":
        row.metrics = {**row.metrics, "actually_executed": False}
    if invalid == "test":
        db_session.query(ORMProblem).filter_by(problem_id="p1").one().test_cases = [
            {"input": {}, "expected_output": 99}
        ]
    db_session.commit()
    if invalid in {"model", "timeout"}:
        # Compare using a fresh draft, as an HTTP client does.
        draft = Evaluation(
            id="draft",
            user_id="test_user",
            model="test-model",
            api_key_id="key-1",
            problem_ids=["p1"],
            strategy_names=["vanilla"],
            generation_timeout_seconds=120 if invalid == "timeout" else 60,
        )
        from api.services.evaluation_reuse import build_plan, reuse_summary

        if invalid == "model":
            with patch("api.auth.service.AuthService") as auth:
                auth.return_value.llm_config.return_value = LLMConfig(
                    provider="openai", model="other-model", api_key=SecretStr("fake")
                )
                plan = build_plan(draft, sessionmaker(bind=db_session.get_bind()))
        else:
            plan = build_plan(draft, sessionmaker(bind=db_session.get_bind()))
        assert reuse_summary(plan)["reused_units"] == 0
    else:
        target = _new_reuse_evaluation(
            db_session,
            problem_ids=["p1"],
            strategies=["chain_of_thought"] if invalid == "strategy" else None,
        )
        assert db_session.get(Evaluation, target).reused_units == 0
        integration_harness.execute_calls.clear()
        assert _execute_for_reuse(db_session, target)["status"] == "completed"
        assert len(integration_harness.execute_calls) == 1


@pytest.mark.parametrize("boundary", ["file_after", "sql_after"])
def test_web_incremental_replay_preserves_cost_and_progress(
    db_session, integration_harness, monkeypatch, boundary
):
    from src.task_service import TaskStore

    source = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
    _execute_for_reuse(db_session, source)
    _seed_problem(db_session, "p2")
    db_session.commit()
    target = _new_reuse_evaluation(db_session, problem_ids=["p1", "p2"])
    save, commit = TaskStore.save, db_session.commit
    lost = False

    def crash():
        nonlocal lost
        lost = True
        raise SystemExit("reuse commit window")

    def save_at_boundary(store, record):
        save(store, record)
        if not lost and boundary == "file_after" and record.units[0].status == "completed":
            crash()

    def commit_at_boundary():
        committed = db_session.query(EvaluationResult).filter_by(evaluation_id=target).count()
        commit()
        if not lost and boundary == "sql_after" and committed:
            crash()

    with monkeypatch.context() as m:
        m.setattr(TaskStore, "save", save_at_boundary)
        m.setattr(db_session, "commit", commit_at_boundary)
        with pytest.raises(SystemExit, match="reuse commit window"):
            _execute_for_reuse(db_session, target)
    assert lost
    integration_harness.execute_calls.clear()
    assert _execute_for_reuse(db_session, target)["status"] == "completed"
    assert _execute_for_reuse(db_session, target)["status"] == "completed"
    ev = _reload(db_session, Evaluation, target)
    assert ev.completed_count == 2
    assert ev.spent_usd == pytest.approx(integration_harness.cost)
    assert integration_harness.execute_calls == [("vanilla", "p2")]
    assert db_session.query(EvaluationResult).filter_by(evaluation_id=target).count() == 2


def test_web_incremental_pause_resume_uses_submitted_problem_versions(
    db_session, integration_harness, monkeypatch
):
    source = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
    _execute_for_reuse(db_session, source)
    for pid in ["p2", "p3"]:
        _seed_problem(db_session, pid)
    db_session.commit()
    target = _new_reuse_evaluation(
        db_session, problem_ids=["p1", "p2", "p3"], budget=integration_harness.cost / 2
    )
    integration_harness.execute_calls.clear()
    assert _execute_for_reuse(db_session, target)["status"] == "paused"
    ev = _reload(db_session, Evaluation, target)
    assert ev.completed_count == 2 and ev.spent_usd == pytest.approx(integration_harness.cost)
    old = db_session.query(ORMProblem).filter_by(problem_id="p3").one().description
    db_session.query(ORMProblem).filter_by(problem_id="p3").one().description = (
        "Changed while paused"
    )
    ev.budget_cap_usd = 100
    ev.status = "pending"
    db_session.get(AsyncTask, ev.async_task_id).status = "pending"
    db_session.commit()
    execute = AlgorithmHarness._execute_problem

    def verify_frozen(harness, strategy_config, problem, strategy, sandbox):
        assert problem.problem_id == "p3" and problem.description == old
        return execute(harness, strategy_config, problem, strategy, sandbox)

    monkeypatch.setattr(AlgorithmHarness, "_execute_problem", verify_frozen)
    assert _execute_for_reuse(db_session, target)["status"] == "completed"
    ev = _reload(db_session, Evaluation, target)
    assert ev.completed_count == 3
    assert ev.spent_usd == pytest.approx(2 * integration_harness.cost)
    assert integration_harness.execute_calls == [("vanilla", "p2"), ("vanilla", "p3")]


def test_web_incremental_unknown_original_cost_does_not_charge_or_pause(
    db_session, integration_harness
):
    source = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
    _execute_for_reuse(db_session, source)
    original = db_session.query(EvaluationResult).filter_by(evaluation_id=source).one()
    original.metrics = {**original.metrics, "cost_unknown": True, "cost_known": False}
    db_session.commit()
    target = _new_reuse_evaluation(db_session, problem_ids=["p1"], budget=0)
    assert _execute_for_reuse(db_session, target)["status"] == "completed"
    ev = _reload(db_session, Evaluation, target)
    row = db_session.query(EvaluationResult).filter_by(evaluation_id=target).one()
    from api.services.evaluation_service import _cost_summary

    assert row.metrics["cost_unknown"] is True
    assert row.metrics["new_cost_unknown"] is False
    assert _cost_summary(ev)["unknown_cost_count"] == 0
    assert ev.spent_usd == 0


@pytest.mark.parametrize("invalid", ["missing", "damaged", "environment"])
def test_web_incremental_rejects_corrupt_or_incompatible_plan(
    db_session, integration_harness, monkeypatch, invalid
):
    source = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
    _execute_for_reuse(db_session, source)
    target = _new_reuse_evaluation(db_session, problem_ids=["p1"])
    ev = db_session.get(Evaluation, target)
    if invalid == "missing":
        ev.reuse_plan = None
    elif invalid == "damaged":
        ev.reuse_plan = {**ev.reuse_plan, "units": []}
    else:
        monkeypatch.setenv("OPENAI_BASE_URL", "https://changed-endpoint.invalid/v1")
    db_session.commit()
    integration_harness.execute_calls.clear()
    with pytest.raises(ValueError, match="(plan|configuration)"):
        _execute_for_reuse(db_session, target)
    assert integration_harness.execute_calls == []
    assert db_session.query(EvaluationResult).filter_by(evaluation_id=target).count() == 0


@pytest.fixture
def real_quality_runtime(monkeypatch, auth_ok):
    """Real strategies, Harness and analyzers; only model and sandbox are offline doubles."""
    from src.models import LLMResponse, SandboxResult, TokenUsage

    class Client:
        def generate(self, *args, **kwargs):
            return LLMResponse(
                text="```python\ndef solution(nums, target):\n    return [0, 1]\n```",
                model="test-model",
                usage=TokenUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            )

    sandbox = Mock()
    sandbox.health_check.return_value = (True, "OK")
    sandbox.execute.return_value = SandboxResult(status="success", all_passed=True)
    sandbox.execute_with_memory_profiling.return_value = {
        1: {"peak_bytes": 128, "current_bytes": 64}
    }

    def prepare(config):
        assert config.backend == "docker"  # Web never opts into host execution.
        sandbox.config = config
        return sandbox

    monkeypatch.setattr("src.harness.LLMClient", lambda config: Client())
    monkeypatch.setattr("src.harness.SandboxExecutor", prepare)
    monkeypatch.setattr(run_evaluation_task, "update_state", lambda *args, **kwargs: None)
    return sandbox


@pytest.mark.parametrize("enabled,fail_analysis", [(False, False), (True, False), (True, True)])
def test_web_worker_real_quality_persists_and_reopens(
    db_session, real_quality_runtime, monkeypatch, enabled, fail_analysis
):
    from api.services.evaluation_quality import quality_summary, saved_quality
    from api.services.evaluation_results_service import _execution_result, _problem_item
    from src.code_quality.analyzer import CodeQualityAnalyzer

    eid = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
    db_session.get(Evaluation, eid).enable_quality_analysis = enabled
    db_session.commit()
    analyze = CodeQualityAnalyzer.analyze
    calls = []

    def observe(self, code, *args, **kwargs):
        calls.append(code)
        if fail_analysis:
            raise RuntimeError("unavailable analyzer")
        return analyze(self, code, *args, **kwargs)

    monkeypatch.setattr(CodeQualityAnalyzer, "analyze", observe)
    assert _execute_for_reuse(db_session, eid)["status"] == "completed"
    row = db_session.query(EvaluationResult).filter_by(evaluation_id=eid).one()
    original = row.execution_payload
    summary = _problem_item(row)["quality_analysis"]
    assert row.status == "success"  # Analysis errors never replace primary outcome.
    if enabled and not fail_analysis:
        assert summary["metrics"]["time_score"] == 97.5
        assert summary["metrics"]["peak_memory_bytes"] == 128
        assert summary["metrics"]["overall_score"] is not None
        assert calls
        real_quality_runtime.execute_with_memory_profiling.assert_called_once()
    elif enabled:
        assert summary["status"] == "failed"
        assert summary["metrics"] is None
    else:
        assert summary["status"] == "disabled"
        assert calls == []
        real_quality_runtime.execute_with_memory_profiling.assert_not_called()
    call_count = len(calls)
    assert _execute_for_reuse(db_session, eid)["status"] == "completed"
    db_session.expunge_all()
    row = db_session.query(EvaluationResult).filter_by(evaluation_id=eid).one()
    assert row.execution_payload == original
    assert quality_summary(saved_quality(row)) == summary
    assert _execution_result(row).quality_metrics == saved_quality(row).quality_metrics
    assert len(calls) == call_count
    assert db_session.query(EvaluationResult).filter_by(evaluation_id=eid).count() == 1


def test_web_quality_sandbox_preflight_never_falls_back(db_session, real_quality_runtime):
    eid = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
    db_session.get(Evaluation, eid).enable_quality_analysis = True
    db_session.commit()
    real_quality_runtime.health_check.return_value = (False, "container unavailable")
    with pytest.raises(RuntimeError, match="Sandbox preflight failed"):
        _execute_for_reuse(db_session, eid)
    assert _reload(db_session, Evaluation, eid).status == "failed"
    real_quality_runtime.execute.assert_not_called()
    real_quality_runtime.execute_with_memory_profiling.assert_not_called()
    assert db_session.query(EvaluationResult).count() == 0


def test_web_multi_round_quality_and_replay(db_session, real_quality_runtime, monkeypatch):
    from api.services.evaluation_quality import quality_summary, saved_quality
    from src.models import SandboxResult
    from src.task_service import TaskStore

    eid = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["multi_round_feedback"])
    db_session.get(Evaluation, eid).enable_quality_analysis = True
    db_session.commit()
    real_quality_runtime.execute.side_effect = [
        SandboxResult(status="failed", all_passed=False),
        SandboxResult(status="success", all_passed=True),
    ]
    from src.tasks import evaluation as module

    build = module._build_harness

    def two_round_runtime(*args):
        harness, configs, runtimes = build(*args)
        configs["multi_round_feedback"].max_iterations = 2
        return harness, configs, runtimes

    monkeypatch.setattr(module, "_build_harness", two_round_runtime)
    save = TaskStore.save
    lost = False

    def crash_after_saved(store, record):
        nonlocal lost
        save(store, record)
        if not lost and any(unit.status == "completed" for unit in record.units):
            lost = True
            raise SystemExit("quality checkpoint persisted")

    with monkeypatch.context() as m:
        m.setattr(TaskStore, "save", crash_after_saved)
        with pytest.raises(SystemExit, match="quality checkpoint persisted"):
            _execute_for_reuse(db_session, eid)
    assert lost
    assert _execute_for_reuse(db_session, eid)["status"] == "completed"
    row = db_session.query(EvaluationResult).filter_by(evaluation_id=eid).one()
    summary = quality_summary(saved_quality(row))
    assert len(summary["iterations"]) == 2
    assert all(item["metrics"]["time_score"] == 97.5 for item in summary["iterations"])
    assert summary["evolution"]["available"] is True
    before = row.execution_payload
    assert _execute_for_reuse(db_session, eid)["status"] == "completed"
    assert row.execution_payload == before
    assert real_quality_runtime.execute.call_count == 2
    ev = _reload(db_session, Evaluation, eid)
    assert ev.completed_count == 1 and ev.failed_count == 0


@pytest.mark.parametrize("change_config", [False, True])
def test_web_quality_pause_resume_preserves_metrics(
    db_session, real_quality_runtime, change_config
):
    from api.services.evaluation_results_service import _problem_item

    eid = _seed_evaluation(db_session, problem_ids=["p1", "p2"], strategy_names=["vanilla"])
    ev = db_session.get(Evaluation, eid)
    ev.enable_quality_analysis = True
    db_session.commit()
    with patch.object(run_evaluation_task, "update_state") as progress:

        def pause_after_one(*args, **kwargs):
            row = db_session.get(Evaluation, eid)
            if row.completed_count == 1:
                db_session.get(AsyncTask, row.async_task_id).status = "paused"
                db_session.commit()

        progress.side_effect = pause_after_one
        assert _execute_for_reuse(db_session, eid)["status"] == "paused"
    row = db_session.query(EvaluationResult).filter_by(evaluation_id=eid).one()
    first_problem_id = row.problem_id
    before = _problem_item(row)["quality_analysis"]
    ev = db_session.get(Evaluation, eid)
    ev.status = "pending"
    ev.enable_quality_analysis = not change_config
    db_session.get(AsyncTask, ev.async_task_id).status = "pending"
    db_session.commit()
    if change_config:
        with pytest.raises(ValueError, match="fingerprint"):
            _execute_for_reuse(db_session, eid)
        assert real_quality_runtime.execute_with_memory_profiling.call_count == 1
    else:
        assert _execute_for_reuse(db_session, eid)["status"] == "completed"
        assert real_quality_runtime.execute_with_memory_profiling.call_count == 2
    first = (
        db_session.query(EvaluationResult)
        .filter_by(evaluation_id=eid, problem_id=first_problem_id)
        .one()
    )
    assert _problem_item(first)["quality_analysis"] == before


def test_web_quality_no_memory_samples_and_compatible_reuse(db_session, real_quality_runtime):
    from api.services.evaluation_quality import quality_summary, saved_quality
    from api.services.evaluation_reuse import build_plan, reuse_summary

    real_quality_runtime.execute_with_memory_profiling.return_value = {}
    source = _seed_evaluation(db_session, problem_ids=["p1"], strategy_names=["vanilla"])
    db_session.get(Evaluation, source).enable_quality_analysis = True
    db_session.commit()
    assert _execute_for_reuse(db_session, source)["status"] == "completed"
    row = db_session.query(EvaluationResult).filter_by(evaluation_id=source).one()
    summary = quality_summary(saved_quality(row))
    assert summary["status"] == "partial"
    assert summary["metrics"]["peak_memory_bytes"] is None
    assert summary["metrics"]["memory_score"] is None
    assert "memory_score_unavailable" in summary["notes"]
    target = _seed_evaluation(
        db_session, problem_ids=["p1"], strategy_names=["vanilla"], seed_problem_ids=[]
    )
    ev = db_session.get(Evaluation, target)
    ev.enable_quality_analysis = True
    ev.reuse_history = True
    ev.reuse_plan = build_plan(ev, sessionmaker(bind=db_session.get_bind()))
    ev.reused_units = reuse_summary(ev.reuse_plan)["reused_units"]
    assert ev.reused_units == 1
    db_session.commit()
    with patch(
        "src.tasks.evaluation._build_harness",
        side_effect=AssertionError("reused quality needs no runtime"),
    ):
        assert _execute_for_reuse(db_session, target)["status"] == "completed"
    reused = db_session.query(EvaluationResult).filter_by(evaluation_id=target).one()
    assert quality_summary(saved_quality(reused)) == summary
    assert real_quality_runtime.execute_with_memory_profiling.call_count == 1
