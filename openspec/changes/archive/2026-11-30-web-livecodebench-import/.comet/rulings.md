# Preset file-count authorization

- status: active
- workflow: tweak
- decision: continue-on-file-count-only
- scope: issue #532 的原始缓存预览、确认导入、来源详情、翻译和本地验收；预期约 10–12 个交付文件。
- allowed-file-categories: implementation, tests, user-docs, config, generated
- authorization-basis: user-explicit
- reason: 已向用户展示新增 Web API、前后端与测试范围、文件数和 direct/direct/off 配置；用户明确回复“继续”。实现沿用现有转换、文件存储、导入和评估链路，不新增数据库模式、依赖或架构层。

- observed-delivery-files: 13（implementation 10、tests 2、user-docs 1）；额外文档文件只补充已确认接口的 OpenAPI 说明，范围、验收与风险不变。
