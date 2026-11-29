# #530 Web 质量与演化分析验收

- Change：`web-quality-evolution-analysis`；基线：`666af9f26176a40566014dcbadcd70408a483777`。
- 工作区：独立 worktree；分支：`comet/web-quality-evolution-analysis`；目标分支：`main`。
- 配置：tweak、direct/direct、review_mode=off。用户已确认方案、继续 tweak 和文件数复核范围。
- 结论：7 项增量需求、15 个场景均有实现和验证证据；9/9 任务完成。未发现 CRITICAL/IMPORTANT 或需改变已批准行为的偏差。

## 完整性、正确性与一致性

| 规格要求 | 实现 | 场景证据 |
| --- | --- | --- |
| Web 评估可选质量分析 | 请求/响应、Evaluation 新列、0012 迁移、普通和异步创建、worker 上下文 | `test_quality_option_persists_across_http_creation_paths` 覆盖省略/false/true、普通/选题/集合版本及列表/重读；`test_async_create_persists_quality_option`；迁移回填/降级/PostgreSQL SQL；`test_web_worker_real_quality_persists_and_reopens` 使用真实策略、Harness 与分析器 |
| 部署沙箱与失败约定 | 共享配置仍使用 Docker 默认及原资源约束；不增加宿主选项；工具异常保留 None | worker 测试断言 backend=docker；关闭不分析/不采样、分析抛错主评估仍成功；预检失败保留主流程失败且无结果；Black 缺失/超时及 Flake8 错误回归；无内存样本保持 null |
| 质量配置与恢复复用一致 | Web 指纹、固定计划和检查点校验加入开关；原 upsert 和成本增量回放保持 | `test_quality_option_changes_reuse_and_validates_fixed_plan`；`test_web_quality_pause_resume_preserves_metrics` 覆盖恢复及开关不匹配；`test_web_multi_round_quality_and_replay` 在检查点完成后模拟退出再回放；兼容质量结果全复用且不创建 runtime |
| 读取已保存质量与演化 | `saved_quality` 仅恢复质量字段与必要元数据，API 不返回代码、原文或用例 | `test_stored_quality_details_reports_and_shared_evolution` 覆盖两轮、单轮、非相邻有数据、本人重开/他人 404，以及禁止读取时分析；`private-code-marker` 和 `private-round-marker` 不出现在响应 |
| 导出已持久化质量指标 | 报告恢复最终/逐轮数据，JSON 与 Markdown/HTML 共用质量投影、共享演化判定；CSV 保留列 | 上述报告测试逐一检查最终指标、缺失内存、演化存在/不存在及无原始代码；既有结果、CSV、费用与迭代回归通过 |
| 创建时选择分析 | 默认关闭表单、资源开销提示、草稿请求与复用预览失效 | 前端 payload、creation 与 client 测试；浏览器真实填写表单，捕获 `enable_quality_analysis: true`，不是只检查控件存在 |
| 详情质量与不可用原因 | 可折叠最终各维度、逐轮分数及演化变化；缺失保留未知；双语文案 | 浏览器覆盖关闭、可用多轮、单轮不足、部分可用和失败、刷新重开、中英文切换；无 pageerror；前端 389 项测试及构建/lint 通过 |

完整性检查覆盖当前 tasks 与全部 delta；正确性映射覆盖全部 15 场景；设计一致性核对了单开关、原沙箱、单元幂等、配置兼容、安全投影与共享演化条件。代码结构沿用现有 service/client 模式，未改 CLI 的增量指纹契约。

## 实际检查

所有命令在本 change 工作区执行，Python 使用主仓库已有 `.venv`；带工具的测试把该 `.venv/bin` 加入 PATH，`MPLCONFIGDIR=/tmp/530-mpl`。初次缺少 PATH 暴露工具不可用，以及本机 socket 受限；使用已有工具和本地端口权限后相关检查均通过。

| 命令或检查 | 结果 | 日志 |
| --- | --- | --- |
| `python -m pytest tests/test_api_evaluation_reuse.py tests/test_evaluation_service_async.py tests/test_api_versioning.py tests/test_celery_tasks.py tests/test_evaluation_result_iterations.py tests/test_evaluation_results_service.py tests/test_code_quality -q --no-cov` | 257 passed | `/tmp/530-backend-regression.log` |
| `python -m pytest tests/test_evolution_e2e.py tests/reporting/test_evolution_report.py tests/reporting/test_quality_report.py tests/test_code_quality tests/test_api_evaluation_results.py tests/test_evaluation_artifacts.py -q --no-cov` | 161 passed（与上一组有重叠，不相加） | `/tmp/530-shared-regression.log` |
| `npm test` | 389 passed，0 failed | `/tmp/530-frontend-tests.log` |
| `npm run build` | TypeScript 与 Vite 通过 | `/tmp/530-frontend-build.log` |
| `npm run lint`、变更前端文件 `prettier --check` | 通过 | `/tmp/530-frontend-lint.log`、`/tmp/530-prettier.log` |
| `python -m mypy src/ --ignore-missing-imports` | 104 source files，无错误 | `/tmp/530-mypy.log` |
| `python -m ruff check .`、`python -m black --check .` | 通过；408 files unchanged | `/tmp/530-ruff.log`、`/tmp/530-black.log` |
| `CHROME_PATH='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' node frontend/scripts/verify-quality-analysis.mjs`（本机 Vite 5178） | 离线浏览器表单请求与质量展示验收通过 | change 内 `evidence/report.json`、`create.png`、`results.png` |
| `comet classic openspec -- validate web-quality-evolution-analysis --strict`、`git diff --check` | 通过 | 当前规格与 diff |

## 验证边界及部署说明

- 使用 mock 模型与沙箱，固定样本经真实策略、Harness 和质量分析器处理；未调用付费供应商、未在真实部署 Docker 中执行用户代码。浏览器验证替换 HTTP 响应，属于 UI 集成，不能冒充真实 Web E2E；后端创建/执行/持久化/报告链路由对应测试分段核对。
- SQLite 迁移实际升降级、旧行回填已验证；PostgreSQL 检查生成 SQL，未连接在线 PostgreSQL。
- 现有 Web 策略配置默认单轮，本次不提高模型调用次数。质量开关不改变策略轮次；单轮显示无可用演化数据。两轮固定执行轨迹通过真实多轮策略和共享判定验证。
- 分析缺失维度不参与伪造评分，静态复杂度是估计；内存是公开用例中沙箱内 Python 分配峰值，不是 RSS。
- 部署先应用 0012 数据迁移。API 契约版本 1.10.0，冻结基线仅新增三个既有组件的可选布尔属性。旧请求默认关闭；历史未保存质量时明确显示未记录。
- review_mode=off：独立 reviewer 未执行，不作为通过项；已完成实现者差异与规格核对。此次无需付费调用、全仓库 coverage 门槛或额外在线验收。
- pytest 输出既有 Pydantic/datetime 弃用提示；Vite 输出既有大 chunk 提示，不影响本次检查结果。

## 范围复核

交付业务/测试/用户文档 34 文件（implementation 21、tests 11、user-docs 2），另有本报告和 Comet 需求、rulings、walkthrough 与离线浏览器证据。新增 API 契约版本、工具失败处理与脚本均对应批准验收。按 `rulings.md` 的现行授权继续 tweak，无新增执行架构、依赖或权限。
