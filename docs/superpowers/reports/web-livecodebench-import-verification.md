# 验收报告：web-livecodebench-import

日期：2026-11-30。来源：[issue #532](https://github.com/JayNey/LLM-Algorithm-Harness/issues/532)。

## 结论

已完成 7/7 个任务，并按完整规格验证方法核对 3 个新增要求和 8 个场景。当前候选符合 proposal、delta spec 和简短 design，未发现本次范围内的 CRITICAL、IMPORTANT、WARNING 或设计偏差。采用已确认的 tweak direct/direct/off，不要求 RED/GREEN 或独立审查。

| 维度 | 实际结果 |
| --- | --- |
| 完整性 | 7/7 tasks 完成，3/3 要求有实现与验收证据 |
| 正确性 | 8/8 场景覆盖，CLI 字段一致性、持久化与评估冻结路径均通过 |
| 一致性 | 复用既有转换器、上传边界、临时文件、导入作业、去重与评估模型；无新数据库模式或依赖 |

## 场景与实现映射

| delta spec 场景 | 实现及证据 |
| --- | --- |
| JSON 和 JSONL 与 CLI 一致 | `api/files/livecodebench.py:convert_cache` 复用转换器；`test_preview_matches_cli_and_confirm_preserves_every_field` 对两种格式逐字段比较 CLI、临时标准文件和导入后题目；浏览器核对实际版本、日期、难度、limit 和原始字节摘要 |
| 非法配置和不支持的缓存被拒绝 | `LiveCodeBenchOptions`、严格 JSON、共享文件名校验、结构/字节/条目数限制，以及 `UploadBoundaryMiddleware`；参数化 API 测试与浏览器格式/日期测试通过 |
| 坏记录及不安全测试载荷反馈 | 原始非对象和转换失败记录返回安全索引；压缩/pickle 字符串不解码，保留人工补全说明；API 和页面均验证零匹配、坏记录和补全提示 |
| 确认后追加并跳过重复 | 预览文件 ID 对应不可变标准题目，页面使用现有 `/problems/import` 的 append 作业；重复导入返回 duplicates；浏览器检查实际确认参数、导入报告和导出题目 |
| 预览所属用户和存储限制 | 现有 FileStore 按所属用户、TTL、完整性、容量校验；API 验证外人引用、过期、篡改、过多题目和用户配额均被拒绝或记录失败 |
| 修改条件与重复操作 | 页面输入变化清空预览，复用 submitLock、jobId 与 session marker；浏览器双击只产生一次预览/导入，延迟真实响应后切换登录会话不复用旧结果 |
| 重新查看和用于评估 | 本人详情公开受限来源摘要，不下发测试内容；浏览器刷新后重开详情保留来源版本、摘要、筛选和测试数量；API 创建评估后检查 `_resolve_execution_context` / `_freeze_problem` 的完整题目，不调用模型 |
| 来源详情隔离 | 本人详情接口按用户查询，API 对另一账号返回 404；预览/详情不包含隐藏测试输入输出；非标准元数据兼容测试不造成 500 或回显嵌套内容 |

## 实际检查

工作目录为本 change 绑定的独立 worktree；Python 命令使用主仓库现有虚拟环境并设置 `PYTHONPATH=.`，避免 editable 安装回到主目录。

- `python -m pytest tests/test_web_livecodebench_import.py tests/test_livecodebench_importer.py tests/test_api_files.py tests/test_leetcode_import_lifecycle.py tests/test_leetcode_batch_import.py tests/test_api_documentation.py --no-cov -q`：190 passed。日志 `/tmp/lcb-backend-verified.log`。
- 最终元数据兼容处理后，`python -m pytest tests/test_web_livecodebench_import.py --no-cov -q`：31 passed，覆盖受影响代码及新增的 3 个兼容场景。日志 `/tmp/lcb-targeted-final.log`。
- `frontend: npm run build`：TypeScript 与 Vite 成功。日志 `/tmp/lcb-frontend-build.log`。
- `frontend: node --experimental-strip-types --test src/problems/*.test.ts src/i18n/*.test.ts`：29 passed。日志 `/tmp/lcb-frontend-tests.log`。
- Ruff、Black、ESLint、Prettier 覆盖本次 Python/前端源码和测试脚本，均通过；`git diff --check` 通过。
- `mypy api/files/livecodebench.py api/files/service.py`：无类型问题。
- `comet classic openspec -- validate web-livecodebench-import --strict`：通过；OpenSpec apply 确认 7/7 完成。
- `frontend: LCB_PYTHON=<venv-python> LCB_BROWSER=<installed-Chrome> node scripts/verify-livecodebench.mjs`：9 项真实浏览器/API验收通过。仅以本地同步调用替换 Celery 派发，认证、multipart、转换、文件存储、作业处理、题库和详情均使用真实服务及临时 SQLite。日志 `/tmp/lcb-browser-result.log`；截图与逐项记录位于 `/var/folders/h1/2__wtbn123jg2d6k8_c8q19m0000gn/T/lcb-browser-qABWyn/`。已查看页面截图；临时 API 和 Vite 进程已退出，8093/5193 端口不再监听。

## 诊断与验证边界

扩展类型诊断 `mypy api/files/middleware.py api/routes/files.py` 存在两处既有错误：middleware 的 token 可空赋值，以及 routes 的 artifact service 返回 Any。在主目录基线分别可复现于第 52、355 行；当前候选因新增代码偏移为第 57、417 行。该扩展诊断并未标记通过；本次新增转换模块和 FileService 的定向类型检查通过。它们不涉及本次行为或本次新增代码。

现有 Pydantic/datetime 弃用提示和 Vite chunk 大小提示保留。测试使用固定小数据、mock 派发与本地数据库；不验证远端抓取、不运行真实 Celery/Redis 队列或付费模型调用。任务要求的评估输入解析和冻结已直接验证。

此前测试脚本遇到浏览器缺少独立 Playwright 安装、Ant Design 虚拟选项/加载图标定位，以及延迟响应交付时序问题；均定位为验收脚本问题并修正，最终完整一轮 9 项通过。一次自动权限审查超时后按工具要求仅重试一次，随后获准并完成执行；无待处理权限阻塞。

## 范围与归属

13 个交付文件：10 个实现文件、2 个测试文件、1 个 API 文档文件。超过 tweak 提示阈值的范围已在 Open 明确展示并获得用户“继续”确认，授权见 `.comet/rulings.md`。额外文档只补齐同一 API 的现有 OpenAPI 说明。源码、测试、翻译和文档均属于 #532。

主目录原有未跟踪 `data/tasks/` 未修改、未纳入交付。独立 worktree 中测试产生的运行文件亦不属于实现交付。当前分支为 `comet/web-livecodebench-import`，目标及 PR base 为 `main`，remote 为 `origin`。归档与 Git 交付仍等待用户选择 local/push/pr。
