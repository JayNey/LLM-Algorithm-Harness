# PR #544 合并验收

## 冲突原因

LiveCodeBench 分支基于本地 `main` 的 `b7524e28`，远端 `main` 已合入 Codeforces 功能 #543，推进到 `424b7b1758544b0385b21ab7edfc1b87945eb1a1`。两项功能在共享导入链路的相同位置增加代码，Git 无法自动合并。

先用 `git merge-tree --write-tree --name-only HEAD origin/main` 模拟确认以下 5 个冲突文件，再将远端 main 合入原 PR 分支；保留原提交，不改写历史。

- `api/files/service.py`：保留两来源的转换/导入方法及安全来源摘要。
- `frontend/src/pages/Problems/ProblemsPage.tsx`：合并 LiveCodeBench 的 file_id 确认分支与 Codeforces 的 keys 批量/重试分支，保留共用提交锁、会话隔离和进度恢复。
- `frontend/src/i18n/en-US.ts`、`frontend/src/i18n/zh-CN.ts`：同时保留两来源的文案。
- `openspec/specs/frontend/problems-management/spec.md`：保留双方全部要求，逐块比较两个父提交，确认 18 个唯一要求完整保留。

## 端点契约补齐

扩展端点矩阵检查发现，原 LiveCodeBench 实现未登记新预览路径的单元用例，个人题目详情预期亦缺少新增的可空 `livecodebench` 字段。已在 `tests/unit/test_api_endpoints.py` 补齐；未为适配旧预期而删减公开行为。

## 验证

- `PYTHONPATH=. python -m pytest tests/test_web_livecodebench_import.py tests/test_livecodebench_importer.py tests/test_api_files.py tests/test_leetcode_import_lifecycle.py tests/test_leetcode_batch_import.py tests/test_api_documentation.py tests/test_codeforces_importer.py tests/unit/test_api_endpoints.py --no-cov -q`：**1,237 passed**。日志 `/tmp/lcb-merge-final-backend.log`。
- `frontend: node --experimental-strip-types --test src/problems/*.test.ts src/i18n/*.test.ts`：**31 passed**。日志 `/tmp/lcb-merge-frontend.log`。
- `frontend: npm run build`：TypeScript/Vite 通过，保留现有 chunk 大小提示。日志 `/tmp/lcb-merge-build.log`。
- `mypy api/files/livecodebench.py api/files/service.py`、相关 Ruff/Black 与 ESLint/Prettier、`git diff --check` 均通过。
- `frontend: LCB_PYTHON=<venv-python> LCB_BROWSER=<Chrome> node scripts/verify-livecodebench.mjs`：**9 项通过**，真实隔离 API/临时数据库，Celery 派发使用本地处理，无付费模型调用。日志 `/tmp/lcb-merge-browser.log`，截图与逐项记录在 `/var/folders/h1/2__wtbn123jg2d6k8_c8q19m0000gn/T/lcb-browser-39B0uF`。
- `frontend: CHROME_PATH=<Chrome> PROBLEM_BASE_URL=http://127.0.0.1:5180 PROBLEM_QA_DIR=/tmp/lcb-merge-codeforces-qa node scripts/verify-problems.mjs codeforces`：**7 项通过**，使用 main 既有浏览器 fixture，检查实际筛选请求、勾选确认、任务恢复、部分失败重试、重复跳过及来源详情。日志 `/tmp/lcb-merge-codeforces-browser.log`。

两个来源的入口与既有 LeetCode/文件导入均保留。临时浏览器测试服务已停止，测试产生的运行锁不纳入提交。原已封存的 Comet 归档材料保持原样，本报告单独记录后续合并验收。
