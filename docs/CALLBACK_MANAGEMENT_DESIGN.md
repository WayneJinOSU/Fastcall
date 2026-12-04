# 回调管理设计（多地址 + 合并单条 + AI 分析）

> 状态：已与 Codex 完成三轮评审（必要性 / 交互精简 / 终审），本文档为实施基线。
> 前提：开发环境，不做向前兼容；旧的 env secret、`secret_ref`、任务级 `callback_url` 全部废弃。

## 1. 目标与范围

- 租户在 Console 自助管理回调：N 个接收地址 + 一把签名密钥，配置即生效，无需运维介入。
- **每通电话、每个地址、恰好一条通知**：状态结果与 AI 分析合并发送。
- 接入闭环：生成密钥 → 配置地址 → 测试回调 → 查看投递/失败重投 → 文档与验签示例。
- 明确不做：事件订阅矩阵、fan-out 之外的按事件路由、两阶段密钥轮换、内嵌 mock 接收端、在线请求编辑器、任意事件重放、批量重投、原始生产响应体查看、payload 编辑抽屉、转写/录音入回调。

## 2. 数据模型

### 2.1 新表与变更

- **`webhook_endpoint`**（新）：`id / tenant_id / url / status(active|deleted) / created_at / updated_at`。
  地址删除 = 软删除；删除时取消其 pending/waiting 投递，worker 发送前复查 active。
- **`webhook_credential`**（重建为租户密钥）：`tenant_id`(唯一) / `secret_ciphertext` / `key_version` / `secret_set_at`。
  AAD 固定 `tenant:{tenant_id}:webhook-secret`，worker、测试发送、轮换全路径一致；只显示一次，立即轮换 + 强警告。
- **`webhook_delivery`**（扩展）：
  - `endpoint_id`（新，关联 endpoint）+ `endpoint_url` 快照；
  - **唯一约束 endpoint 化**：fan-out 后同一事件 N 条记录，公开 `event_id` 各地址相同；幂等键 = `(endpoint_id, event_id)`；
  - 分析等待状态机：`waiting_analysis(bool) / analysis_wait_until / analysis_ready_at`；
  - `analysis_status`：`not_applicable`(未接听) / `ready`(已合并) / `timed_out`(超时降级)；
  - payload 在**首次发送前冻结**（含分析结果），此后重试/reset 永远使用同一 body。
- **`outbound_task`**：删除 `callback_url` / `callback_secret_ref` 两列及全部引用。
- **`outbound_call_analysis`**（已有表，启用）：原子 upsert；`analysis_id`(幂等) / `version` / `claim_generation` 校验。

### 2.2 密钥与凭据

- 生成/轮换仅限 owner/admin + CSRF + 审计；明文只在成功响应出现一次（`Cache-Control: no-store`），弹窗禁止遮罩误关。
- 废弃 `FASTCALL_WEBHOOK_SECRETS_JSON`（compose/bootstrap/Settings 同步删除）、`bind_webhook_secret`、`webhook_secret_refs`。

## 3. 事件模型与时序

### 3.1 事件集

`contact.completed` / `contact.result_changed`（沿用全局开关）/ `task.completed` / `task.cancelled` / `webhook.test`（仅测试通道）。

body 与 header 同时携带 `event_type`（新增 `X-FastCall-Event-Type`）；**body 中的 event_type 为权威**，header 仅用于快速路由，二者必须一致。

### 3.2 contact.completed 合并规则（核心）

| 情形 | 行为 |
|---|---|
| 未接听 / 无有效对话 | 立即发送，`analysis_status=not_applicable`，无 analysis 块 |
| 已接听且有有效对话 | 进入等待：`waiting_analysis=true`，`analysis_wait_until=now+60s`，**等待不计投递次数** |
| 窗口内分析到达 | 写 `analysis_ready_at`，冻结含分析的 payload，`analysis_status=ready`，立即发送 |
| 超时仍无分析 | 冻结无分析 payload，`analysis_status=timed_out`，发送；**之后不再补发** |

- **"有效对话"由 agent 在生命周期事件里显式上报**（`has_valid_dialogue` / `user_turn_count`）；`answered_at` 仅代表接通，不能推断对话有效。
- 分析早于通话结束到达：直接合并，不进入等待。
- 等待期间租约/重试语义：等待不是投递尝试；只有真正 HTTP 发送才计 attempt。
- 分析晚于窗口到达：仍保存分析（查询可用），但不改变已发通知。

### 3.3 事件间顺序（明确契约）

- **不保证跨事件顺序**：`task.completed` 可能早于最后一条 `contact.completed`（最多 60s 窗口）；`result_changed` 同理。
- 接收端按 `result_revision` 应用更新、按 `event_id` 幂等；文档明确写出该无序契约。第一期不引入 per-endpoint sequence/barrier。

### 3.4 fan-out 产生点改造

`call_results.py` / `task_control.py` / `call_checks.py` 不再读 `task.callback_url`；按任务租户的 active endpoints 各写一条 delivery。无地址 = 无投递（事件不丢失语义由 Console 查询兜底）。

## 4. 分析回传（agent → Fastcall）

- agent 分析完成后调用 adapter 预留 `POST /internal/v1/calls/{call_id}/analysis`：
  - 请求增加 `claim_generation`（必须等于当前 call generation，拒绝陈旧 session 写入）与 `analysis_id` + `version`（重复 ID 返回原结果，仅更高 version 允许更新）；
  - **原子 upsert**（行锁或 `INSERT ... ON DUPLICATE KEY UPDATE`），与等待中 delivery 的唤醒同事务；
  - 窗口已关闭：保存分析，响应 `applied_to_webhook=false`。
- **agent 侧必须有界重试或本地 durable outbox**：当前分析仅本地保存、异常只记日志，单次 POST 失败会导致"分析存在但回调缺分析"成为常态故障。
- **payload 白名单投影**：仅 `business_result / tags / summary / analyzed_at`，限制字段与总字节数；内部 ID、原文、transcript 永不进入 webhook。

## 5. 投递 worker 改造

- 密钥按 `delivery.tenant_id` 从 DB 解密（AAD 一致），不再读 env map。
- 每条投递独立 claim + 续租（fan-out 放大发送量，现有批量租约过短会导致重复投递）。
- 发送前复查 endpoint active；2xx 成功，其余按现有退避重试（max_attempts=10）。
- reset 仅允许 failed；沿用冻结的原 event_id 与原 payload。

## 6. 测试回调

- Console 同步直发，**复用同一 sender + CallbackPolicy + 租户密钥**；不写 delivery 表、不计入统计。
- 合成事件：`event_type=webhook.test`、`test=true`、`sample_event_type=contact.completed`、虚构 ID；**不伪装真实业务事件**（防止接收端把虚构联系人落库）。envelope/签名/头部与真实事件同构。
- **DB 原子限流**（不用进程内存）：单租户 5s 冷却 + 10 分钟 5 次，先原子预占再发送。
- 返回：`test_event_id`、HTTP 状态、耗时、稳定错误码；不返回响应 body、DNS 地址、异常原文。
- 写审计（操作者/脱敏地址/结果），不记录密钥。

## 7. Console

**回调设置页**（按当前租户隔离）：
1. 签名密钥卡：状态 + 轮换（一次性弹窗，含复制按钮与"我已保存并关闭"）；
2. 回调地址列表：每行 URL + 测试 + 删除（软删），底部添加地址；说明"每次结果向每个地址各推一次，互不影响"；
3. 最近回调问题：最终失败 N · 待重试 N + 列表（事件/任务/地址/错误+排查提示/尝试/查看投递）；
4. 接入说明（默认折叠）：协议与签名串、四类事件示例、Python/Node 验签代码（与发送端严格一致）、错误排查表。

**任务详情**：新增"回调投递"页签（分页 + 状态过滤入 URL，failed 可"重新投递"）；全局失败列表可深链并预置 failed 过滤。

权限：owner/admin 可写可测可重投；operator/viewer 只读，后端强制。

## 8. API 变更

- Console：`GET/PUT /callback/endpoints`、`POST /callback/endpoints/{id}/test`、`DELETE /callback/endpoints/{id}`、`POST /callback/secret`(生成/轮换)、`GET /callback/issues`、`GET /outbound-tasks/{id}/webhook-deliveries`、`POST /webhook-deliveries/{id}/reset`。
- OpenAPI：任务创建移除 `callback_url` / `callback_secret_ref`。
- Adapter：analysis 接口按第 4 节强化。

## 9. 安全基线

- 保存时 URL 格式校验（https、无 userinfo/fragment/控制字符）；**投递时 SSRF 权威校验不变**（DNS 全量、固定已验证 IP、拒 metadata/loopback、内网仅运维白名单）。
- 密钥密文不出现在任何响应/审计/日志；测试与正式发送共用同一 AAD 解密路径。

## 10. 实施顺序与验收

1. 数据模型 + 密钥/端点控制面 + 审计；
2. fan-out + worker（租户密钥、逐条 claim、endpoint 复查、event_type）；
3. 分析回传（原子 upsert、generation/version、agent 重试）+ 合并状态机 + payload 冻结；
4. 测试回调 + 投递查询/reset API；
5. Console 页面与任务页签；
6. 文档（协议、示例与真实发送一致）+ Docker 重建 + 端到端验证。

**验收**：单测/前端测试全绿；真实链路：两个接收地址各收到一次完整通知；接听电话在窗口内合并分析、超时降级无分析；地址删除后不再投递；failed 重投沿用原 event_id；测试回调与正式验签在示例接收端均通过。

## 11. 明确推迟

两阶段密钥轮换、fan-out 按事件订阅、payload 查看抽屉、批量重投、per-endpoint 顺序保证、补偿拉取分析 API、零停机轮换、多环境配置。
