# Tasks

## 1. Codeforces 公开题源与后端导入

- [x] 1.1 提取可复用的 Codeforces 列表与单题获取能力，保持 CLI 筛选语义；通过 importer mock 测试验证 contest、rating、tags、limit 与转换兼容。 <!-- comet-task:d363d9d5-9575-4567-9aec-8f554dc4bb01 -->
- [x] 1.2 增加有界 Codeforces 请求模型与预览/确认/失败重试路由，限定固定上游、超时、重定向和限流；通过请求校验与 mock 上游测试核对预览不写库及失败映射。 <!-- comet-task:0a2ed8cc-714e-4f7b-b7f4-0767907fe425 -->
- [x] 1.3 复用逐项导入任务和事务追加，支持 Codeforces 进度、重复、部分失败和重试；通过本地 mock 全链路测试验证个人库落盘、公开样例/来源元数据、容量与用户隔离。 <!-- comet-task:ea1900c5-cb93-4987-8721-62e9b1631afb -->

## 2. Web 筛选、确认与反馈

- [x] 2.1 增加前端 Codeforces 类型、请求与结果解析；通过客户端测试核对全部筛选参数、候选、批次进度和重试请求。 <!-- comet-task:332bfa96-ba4e-4b0a-9809-a73af33048c7 -->
- [x] 2.2 增加 Codeforces 表单、候选勾选和结果展示，接入既有提交锁与轮询恢复，扩展来源详情和中英文文案；通过交互验证核对实际输入、请求和结果，确认公开样例提示及会话隔离。 <!-- comet-task:dc0bdaf4-f4a7-4699-b1d2-bdb8cc32cb78 -->

## 3. 集成验收

- [x] 3.1 执行本 change 全部规格场景验证、相关 LeetCode/文件导入回归及前后端静态检查和构建，保存真实结果与变更说明。 <!-- comet-task:c1dfe435-60b2-46c6-9adb-606652a349ee -->

## Workflow follow-up

- 完成 Verify 后按 Comet 流程确认归档与 Git 交付目标。
