# API 版本管理

当前 HTTP 契约版本为 **1.9.0**，URL 主版本为 **v1**。业务接口均使用 `/api/v1/...`；公开文档入口仍是 `/docs`、`/redoc` 和 `/openapi.json`。OpenAPI `info.version` 显示契约版本，Swagger UI 和 ReDoc 读取同一份文档。

采用 URL 版本，而非 `API-Version`、`Accept-Version` 或自定义 Accept 媒体类型的 Header 协商：URL 在 curl、代理、日志和客户端中直接可见，不需要版本相关的 `Vary` 缓存规则。Header 不选择版本，例如 `/api/v1/health` 带 `API-Version: 2` 仍请求 v1；未实现的 `/api/v2/health` 返回 404。不要将 v2 静默降级到 v1。

契约版本使用 `MAJOR.MINOR.PATCH`：主版本对应 URL 的 `vMAJOR`，兼容扩展增加次版本，仅说明勘误增加修订版本。版本声明位于 `api/documentation.py` 的 `API_CONTRACT_VERSION`；概览及各操作明确标注 API v1。应用发布版本独立维护，目前健康检查 `data.version` 和 Python 包版本为 `0.1.0`，不用于选择 API 版本。

## 兼容变更与破坏性变更

Issue #513 的评估执行选项修复是本次经用户明确批准的 v1 行为收紧例外：创建时显式提供 `timeout_seconds` 或 `max_concurrency`，以及 PATCH 显式提供 `timeout_seconds`，从原先成功但未应用改为 HTTP 400 `INVALID_PARAMETER`，错误详情定位到字段；包括显式历史默认值与 `null`。客户端应删除这些字段。省略字段的请求和独立的 `generation_timeout_seconds` 保持原有行为。这不是完全兼容变更，也不授权其他 v1 契约收紧。

本次 OpenAPI 仅为上述遗留字段增加弃用标记、修正描述与示例，保留其历史结构及占位默认值；不将它们视为可配置的执行参数。冻结基线只定向同步已纳入保护的两个评估请求组件中共三处 `deprecated: true`；个人集合版本创建组件继承相同校验与弃用说明，尚未包含在该基线中。严格比较规则保持不变，不重录全量基线。

兼容扩展可以添加新端点、可选请求字段或查询参数。新增响应字段要求客户端忽略未知字段，并确认现有客户端可处理；响应枚举增加值也需检查客户端是否穷举处理。默认值、排序、分页、权限、配额、错误码和副作用都属于契约的一部分，需要结合运行时测试审查。

删除或重命名端点/字段、提高必填要求、收紧输入约束、修改类型、移除已承诺状态码或媒体类型，以及改变认证或错误语义，均需要作为破坏性变更处理。不能仅因为 OpenAPI 检查通过就认定业务行为兼容。

未来破坏性变更在新的 `/api/v2` 主版本中提供，保留 v1 供既有调用方迁移；发布前必须列出替代接口、字段映射、认证/错误差异及迁移示例，并明确并行支持窗口、退役日期与通知方式。没有公告和迁移窗口不得删除已支持的主版本；本次不预设退役日期，也不实现 v2。

WebSocket `/api/v1/ws/progress` 沿用 URL 主版本。其消息格式和关闭码同样受兼容策略约束，但不会出现在 HTTP OpenAPI 基线中，需运行 `tests/test_api_ws.py` 回归。

## 自动兼容性检查

运行：

```bash
python3 -m pytest tests/test_api_versioning.py tests/test_api_documentation.py -q --no-cov
```

`tests/fixtures/openapi-v1.json` 冻结已纳入保护的 HTTP 操作及组件契约。测试直接调用实际应用的 OpenAPI 生成器，不启动 lifespan，不访问数据库、Redis、Docker 或 LLM。现有 GitHub Actions 测试矩阵执行整个 pytest 套件，自动包含此门禁。

门禁允许新增路径、方法和组件，忽略描述、示例、标题等文档注释；既有操作、请求/响应结构、认证、安全方案、约束和全局协议配置发生变化时失败。字段名恰好为 `description` 或 `example` 时仍受保护。这是保守的契约回归检查，可能拦截兼容的 schema 扩展，也可能因 FastAPI/Pydantic 升级引起结构变化而失败。

失败时先检查 pytest 指出的操作或组件，再确认变更是误改、兼容扩展还是破坏性变更。误改应修复；兼容扩展需在 PR 中解释对现有客户端的影响，审查后才可更新基线；破坏性变更应保留 v1 并另建主版本，不能重录基线来放行。基线不得在测试或 CI 中自动更新；确需更新时，从审查过的 OpenAPI 生成同样去除文档注释的 JSON，并提交可读差异。新增操作允许通过门禁，但发布时应将它们加入基线，作为后续版本的保护对象。

评估创建流程在 `EvaluationResponse` 中新增只读响应字段 `can_start`、`can_cancel` 和 `execution_progress`（含 `completed_units`、`total_units`、`percentage`）。本次基线仅同步这些新增字段及 `ExecutionProgress` 组件；原有字段、必填项和请求契约保持不变。现有客户端需忽略未知响应字段，新评估客户端已读取并校验这三个字段。新建评估可以启动、尚不可取消；入队后可能仍为 `pending`，应以操作能力字段判断是否可启动或取消。兼容性门禁继续严格比较既有结构，不自动重录基线。

OpenAPI 门禁覆盖结构契约，不能验证业务语义、动态字典中的未声明字段、WebSocket 帧或外部依赖行为，需与已有 API 单元测试和集成测试一起运行。

1.2.0 为 `KeyCreate.provider` 增加可接受的输入值 `deepseek`。原有三个值、请求字段和响应契约保持；既有前端解析器同步接受新 provider。基线只定向增加该输入枚举值，不重新生成其他组件，也不放宽兼容性门禁。

模型目录整合在 1.1.0 中扩展既有 `GET /api/v1/config/providers`：省略 `api_key_id` 仍返回静态示例，传入本人密钥时返回动态列表。静态 `source=static_examples`，动态 `source=provider_api`；评测模型响应增加 `source/scope`。已审查现有前端只读取 `provider/models/complete`、忽略未知字段，属于兼容扩展。本次仅定向更新该操作的可选查询参数和 `ModelOptions` 新属性，保持既有必填字段、鉴权、错误语义和兼容门禁不变。

1.3.0 增加 `GET /api/v1/datasets` 和三类创建/运行请求的可选 `dataset_id`。原 `dataset_path` 的字符串校验保持，必填约束改为与 `dataset_id` 恰好提供一个，属于接受更多合法输入的兼容扩展；已有合法路径请求继续通过。主版本、操作路径、响应模型、认证与状态码保持。已核对实际 schema 差异，仅定向同步 ExperimentCreateRequest、BenchmarkRunRequest、ABTestCreateRequest 三个请求组件，并保护新增的数据集列表操作，不放宽门禁比较规则。OpenAPI 同时提供旧路径与个人集合的可验证请求示例。

1.5.0 增加当前用户的站内通知接口：分页列表、全量未读数、单条已读、按截止时间全部已读和清空。这些是新增操作，不改变既有路径、字段或错误语义。通知只返回调用者本人的记录，别人的标识返回 404。

1.4.0 增加 `GET /api/v1/benchmarks/suites/{suite_id}/runs`，支持单一状态筛选和稳定分页；运行详情兼容增加 task_id/started_at/completed_at，学习曲线点兼容增加 run_id。既有前端解析器只提取消费字段、忽略新增字段，现有指标、completed-only 统计、请求与错误规范保持；运行及关联任务增加所有者防御校验。基线只追加新历史操作及其引用的新响应组件，既有操作和组件保持原样，不重新生成全量基线。完整契约及空值语义见 [学习曲线指南](learning-curve-tracking.md#http-run-history)。

1.6.0 增加评估文件 publication 状态与独立重试两个操作。既有下载/导出/图表的成功响应兼容增加可选 X-Artifact-Revision、X-Artifact-Completeness 头，版本化内容与头绑定同一不可变快照；旧文件允许不返回这些头。新 Worker 生成 schema_version=1 的产物，旧受信任发布文件仍可读。已独立审查：移除两个新头后，既有三个操作与冻结基线完全相同；请求、媒体类型、响应结构、认证、错误组件和全局协议不变。基线仅定向增加这六处头声明及两个新操作，不重录其他主干新增接口，也不放宽兼容断言。

1.7.0 为 Web 评估创建请求新增可选整数 `generation_timeout_seconds`，取值 1–300，默认 60。评估响应包含生效值，历史记录没有保存值时返回 60。既有客户端可以沿用原请求格式，旧版结果响应缺少该字段时也可由当前 Web 客户端解析。冻结基线仅增加两个评估组件中的该字段。

1.8.0 为 `EvaluationResponse` 增加三个可选响应字段。 `known_cost_usd` 是已知费用小计，无可用金额时为 `null`。 `unknown_cost_count` 是费用未知的单元数，`budget_status` 是任务预算状态。现有请求和原有响应字段继续适用，当前 Web 客户端可读取旧版响应。

1.9.0 增加 Web 增量评估：创建请求的可选 `reuse_history` 默认 false，评估响应可选增加 `reuse_history/reused_units/new_units`，新增只读业务预览 `POST /evaluations/reuse-preview`。现有请求不启用复用时沿用原行为；新前端解析器忽略其他未知字段，并接受没有新字段的旧响应。冻结基线仅定向增加这些可选属性、预览操作及其引用的缺失组件，不改既有必填字段、类型、认证、错误语义或比较规则。结果动态字典新增来源与本次费用，原始度量保留；含复用结果的 CSV 在原有列后追加来源与新增费用列，既有无复用报告的列保持原样。

1.10.0 为 Web 普通评估创建请求与响应新增可选布尔 `enable_quality_analysis`，默认 false。开启后保存并展示实际最终与逐轮指标，使用原部署沙箱；分析开关纳入 Web 复用兼容性。结果动态字典新增安全质量投影，Markdown/HTML 增加分析状态和质量内容；CSV 列契约保持不变。冻结基线仅增加该可选布尔属性，保留其他契约字段。
