# 通话记录与历史对话改造计划

## 目标

在 Console 增加统一通话记录能力：全局列表、五维搜索、右侧快速详情抽屉、完整详情页和历史对话。保持现有任务详情 Call 子表契约不变。

## 已确认的 UI

- 列表默认五列：Call ID、任务名称、状态/结果、记录时间、总时长。
- 默认筛选为 Call ID、记录时间、当前状态；更多筛选包含任务和结束结果。
- 点击行打开右侧详情抽屉，保留列表筛选、分页和滚动位置。
- 抽屉与完整详情页共用数据组合逻辑；完整页用于深入排障。
- 详情顺序：结果头部 → 一行上下文 → 历史对话 → 默认折叠的技术详情。
- 一通 Call 展示一段完整对话，不提供对话段或 Agent Gen 切换。

## 搜索契约

`GET /console/api/v1/calls` 支持：

- `call_id`：trim 后精确匹配，等同于 Agent call_uuid，不受时间范围限制。
- `start_at/end_at`：基于非空 `created_at` 的 UTC 半开区间，默认最近 7 天。
- `task_id`：前端通过任务名称或 customer_task_id 的服务端搜索选择，用户不记内部 ID。
- `status`、`result_code`：分别使用 CallStatus 和单次 Call 结果，AND 组合。
- `cursor/limit`：`created_at DESC,id DESC`，游标绑定 Tenant 和全部筛选。

仅查询当前 Tenant 且 Task `origin=outbound`；排除 Mock。复用脱敏 DTO，批量解析当前页任务名称，不逐行查询。按执行计划评估 `(tenant_id,created_at,id)` 索引。

## 历史对话与权限

- Fastcall BFF：`GET /console/api/v1/calls/{call_id}/transcripts`。
- 先校验 Call 属于当前 Tenant，其他 Tenant 返回 404且不调用 Agent。
- 原始对话仅 owner/admin/operator 可读；viewer 返回 403，不能伪装成空数据。
- 成功读取可写元数据审计，不记录对话正文、完整号码或变量。
- 响应 `Cache-Control: no-store`，前端不持久化对话，不使用 HTML 渲染。

Agent 使用独立 `GET /internal/v1/call-transcripts`，强制提供 call_uuid、organization_id、tenant_id，不使用默认 Tenant。

`call_transcript` 增加可空 organization_id、tenant_id、claim_generation、call_source。新写入从已有通话上下文读取；历史数据只在归属唯一无歧义时回填，不猜 Gen。接口按归属读取，并可使用正式外呼 call_record 做第二层校验。

同一 Call 的 transcript 行按时间和 ID 顺序合并为一个消息流。只投影 user/assistant；system/tool 被过滤；列表 content 提取文本部分。默认最多 50 条底层记录、2000 条消息、约 2 MiB 响应，超限返回明确 truncated 和计数，不截断 JSON。

## 实施切片

1. Fastcall 全局 Call 查询、任务批量摘要、索引与测试。
2. Agent transcript 归属、升级、读取投影、限制与测试。
3. Fastcall BFF 权限、归属校验、审计和降级。
4. 前端列表、抽屉、完整详情、折叠技术详情和 URL 状态。
5. 单元、模拟集成、真实 MySQL、前端构建和真实外呼链路验证。

## 验证门禁

- 跨 Tenant Call/Task/transcript 均不可见，精确查询不泄露存在性。
- 状态、结果、任务、时间和分页正确，无重复或遗漏。
- viewer 不能读取对话，operator 及以上可以；审计和响应不含正文。
- 多底层 transcript 合并为一段，无 Gen 误关联；非法 JSON、列表 content、空对话和超限时行为确定。
- 电话事实、Agent 技术记录、历史对话独立加载和重试。
- 抽屉关闭恢复原列表现场，完整详情按来源返回。
- 后端 `venv/bin/python -m pytest tests/unit`，前端 `npx vitest run && npm run build`。
- Codex 审查实际 diff；BLOCKER/MAJOR 修复后再交付。

不做手机号、多 UUID、Robot/线路筛选、记录导出、录音播放、自由文本或跨库 JOIN。

## 实施与评审结果

已完成计划内功能：全局通话列表、五维搜索、右侧详情抽屉、完整详情页、单段历史对话、折叠技术详情、transcript 归属升级与 SQLite/MySQL 回填、角色权限、元数据审计和独立错误降级。

Codex 初审发现默认时间游标续页、transcript 来源约束、SQLite 回填、权限判断顺序和 JSON 实际字节限制五项 MAJOR。均已修复并补充复现测试；另修复浏览器分页状态、return_to 白名单和文档状态矛盾。Codex 对当前实现最终给出 **PASS**，未发现剩余 BLOCKER/MAJOR。

最终验证：

- 全量 `tests/unit`：449 项通过；唯一失败仍为已知的 pipecat `_observer` 问题。
- 独立 MySQL 8.4：21 项通过，2 项既有 webhook 测试按既有原因排除。
- Console：25 个测试文件、81 项测试通过，TypeScript 与 Vite 生产构建通过。
- `git diff --check` 通过；临时 MySQL 容器已清理。

未进行生产部署或真实生产 SIP 压测。工作区中此前已存在的 App quota 改造文件保持原样，本计划只记录通话记录改造。
