# Web Codeforces 筛选、预览与导入

## Why

Issue #531 要求 Web 个人题库复用 CLI 已有 CodeforcesImporter，支持筛选后预览、勾选确认与后台导入。当前 Web 在线题源仅支持 LeetCode，无法完成此链路。

## What Changes

- 在个人题库导入面板增加 Codeforces，支持 contest、min/max rating、tags 与 limit；标签沿用 importer 的任一匹配语义，并在页面说明。
- 预览只读取公开题源，不写库；每批 1–50 题，确认后仅导入选中项，按当前用户与 problem_id 跳过重复并保留原记录。
- 复用已有后台导入任务、进度、暂停与会话隔离，提供成功、重复、逐项失败及可恢复失败的单题重试。
- 保留题面、输入输出、公开样例、来源与人工补全状态；明确公开样例不代表独立隐藏测试或正式评测覆盖。
- 固定公开上游地址，禁止用户指定网络目标或重定向；限制请求时长、数量、重试和并发，并如实显示限流、超时与访问失败。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `frontend/problems-management`：新增 Codeforces 公开题筛选、预览、确认导入和反馈场景。

## Impact

- 后端：CodeforcesImporter 的可复用列表/详情读取方法、Codeforces 请求模型、FileService、FileStore、files 路由；复用现有任务基础设施，无新服务或数据库表。
- 前端：题库导入组件、请求客户端与类型、个人题目来源展示及中英文文案。
- 验证：本地 mock 上游覆盖筛选到个人库落盘、请求边界、失败反馈、重复及用户隔离；前端请求测试与交互验证，保留 LeetCode 和文件导入回归。
- 预计涉及约 12–16 个交付文件（实现、测试、用户文案），超过 tweak 的 6 文件提示阈值；范围固定为 issue #531，建议继续单个 tweak change。执行配置为 direct/direct/off，验收覆盖本 change 全部规格场景。
- Issue：https://github.com/JayNey/LLM-Algorithm-Harness/issues/531 。
