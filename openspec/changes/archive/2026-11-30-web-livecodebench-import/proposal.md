# Web LiveCodeBench 原始缓存导入

## Why

GitHub issue #532 要求用户直接在 Web 上传 LiveCodeBench 原始 JSON/JSONL 缓存。目前 CLI 已支持安全转换和筛选，而 Web 只接受标准题目数据，用户必须先手工运行 CLI。

## What Changes

- 在个人题库导入面板增加 LiveCodeBench 缓存选择、release_v1 至 release_v6、起止日期、难度和数量上限配置。
- 增加已认证的 multipart 预览 API，复用 LiveCodeBenchImporter 转换，展示筛选结果、来源摘要、版本、坏记录和人工补全提示；预览不修改个人或共享题库。
- 将预览产生的标准题目保存为当前用户所属的临时上传文件，确认后复用现有导入作业追加到个人题库，保留重复跳过、容量限制和账号边界。
- 在本人题目详情中重新查看来源版本、摘要、筛选信息和测试协议摘要；保留完整测试与来源字段用于现有评估流程。
- 对文件类型、UTF-8、字节数、原始条目数、JSON 结构、日期、release 和坏记录给出明确反馈；不执行压缩或 pickle 载荷，不提供远端 URL 抓取。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `frontend/problems-management`：增加 Web LiveCodeBench 原始缓存筛选预览、确认导入和来源信息查看的页面/API 契约。

## Impact

影响文件服务、文件路由、个人题目详情、题库前端类型/客户端/导入组件，以及后端和浏览器验收测试。复用现有导入器、临时上传存储、导入队列和评估解析，不新增数据库表或依赖。

预计涉及约 10–12 个源码、测试及翻译文件；属于 issue #532 内的单一 Web 导入入口，采用 tweak 的简短方案和任务清单。验证使用固定本地缓存、小型恶意数据和 mock，不调用付费模型。
