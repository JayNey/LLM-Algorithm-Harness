# 技术方案

## Context

目标见 proposal.md 与增量规格。LiveCodeBenchImporter 已安全转换 JSON 记录、映射公开与隐藏测试，并记录 release、摘要与筛选条件。Web 文件服务已有临时上传、按用户导入、校验、容量与重复处理；当前个人题目详情只公开题面、LeetCode 链接和补全状态。

## Decisions

1. 新增 LiveCodeBench 专用 multipart 预览端点，接受 file、release、start_date、end_date、difficulty、limit。只读上传的原始字节，不接受本地路径或 URL。校验文件名、类型、原始大小与条目数、严格 JSON 结构、真实 ISO 日期与日期顺序、release_v1 至 release_v6、easy/medium/hard 和正整数 limit。
2. 独立的文件转换辅助模块复用 LiveCodeBenchImporter.transform_to_schema，并以原始字节 SHA-256 设置 source_digest。原始列表顺序、筛选、limit、字段及测试映射与 CLI 一致；补充处理 importer 忽略的非对象记录，并对转换失败返回无敏感原文的索引/字段诊断。
3. 预览保存标准题目为本人所属的临时 JSON 上传，返回 file_id、版本、摘要、筛选、候选元数据、坏记录和人工补全说明。无有效题目时不保存候选文件。响应不返回隐藏测试输入输出。沿用临时文件 TTL、单用户容量和上传限制，原始缓存不永久保存。
4. 确认使用现有 /problems/import 的 append 作业及轮询；file_id 固定绑定预览结果，前端改变条件即清空预览。既有标准导入不增加 JSONL 格式支持，避免把原始缓存误当标准题目。复用现有队列、导入报告、按账号锁和会话边界，不新增数据库模式。
5. 详情响应为 LiveCodeBench 题目增加受限来源摘要，包括 source_version、content_sha256、filters、input_output_mode、entry_point、测试数量和补全说明。前端仅展示这些安全字段，完整题目仍由既有存储与评估链路读取。
6. 前端独立 LiveCodeBench 导入组件与既有 ImportPanel 的提交锁和作业状态配合，输入校验、请求、预览、确认和报告形成完整流程，沿用现有中英文翻译方式。

## Risks / Trade-offs

- 原始缓存过大或恶意嵌套 → 先限制原始字节数，再进行严格 JSON/JSONL 解析、结构和条目数校验；同时检查序列化后的标准上传容量。
- 不安全的测试字符串 → 沿用 importer 的禁用压缩/pickle 解码规则，以人工补全提示保留问题，不改变 CLI 语义。
- 坏记录被过滤或转换失败 → 明确区分筛选未命中、无效记录和可导入题目；错误只含安全索引/静态描述，不回显原文或路径。
- 暂存预览占用容量 → 使用现有用户配额和 TTL；不新增永久预览数据。过期预览要求重新上传。
- 标准导入可能改变字段 → 固定数据测试逐字段对比 CLI、导入后存储和评估冻结输入，确保测试语义和来源元数据保留。

## 验证与实施约束

采用 tweak 的 direct/direct/off 配置：当前会话直接实施，不要求 RED/GREEN，不派发独立审查；完成相关自动化检查与浏览器验收。预计 10–12 个交付文件，均服务于同一 issue 的 API、界面、翻译和测试，未新增依赖或存储模型；Open 确认时一并说明此范围及继续 tweak 的影响。

后端使用固定 JSON/JSONL fixture 测试 CLI 等价、参数和安全校验、预览不改题库、归属/过期/重复/容量、详情重读与 mock 评估。前端验证实际表单参数、错误、条件改变、提交锁、导入及详情；运行类型检查、格式检查、相关测试与浏览器流程。全部本地执行，不调用付费模型。

## Migration Plan

无数据迁移。移除新增入口即可回退；已导入的标准题目保持原有格式，可继续浏览、导出和评估。
