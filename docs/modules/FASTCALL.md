# Fast-Call 控制面设计

> 维护说明（2026-12-06）：仅维护四份模块文档——`COLLECTION_AGENT.md`、`FASTCALL.md`、`FASTCALL_ADAPTER.md`、`FASTCALL_CORE.md`；其余 docs 均为历史资料，不再同步。

## 1. 职责与边界

`fastcall` 是外呼控制面，同时承载 Robot Config。负责：

- 单 Organization 多 Tenant、membership、Tenant-bound credential，以及 Tenant 级回调地址与签名密钥管理。
- SIP 供应商接入参数的 Console 管理（含加密凭据）、公司级 Trunk、Tenant grant、统一 DB 选路和一次 route failover。
- Robot 应用、草稿、校验、发布、版本和精确 Resolve。
- 外呼任务、联系人、控制、查询、共享/专属禁呼和结果读取。
- Scheduler 的到期扫描、预留、容量、速率、重试和恢复。
- Webhook Outbox 投递、租约、重试和安全校验。
- 本地 API + Scheduler + Webhook Worker 聚合。

不负责：直接发送 FreeSWITCH 命令、originate、Agent Pipeline 或媒体处理。拨号和挂断执行归属 `fastcall_adapter`。

### 当前运行拓扑

```text
Console/Open API → FastCall API ─┐
Task/Contact 调度 → Scheduler ───┼→ fastcall_core + 共享 MySQL
回调投递 → Webhook Worker ───────┘
                                  │ 按 Call 固定 Cell + Trunk
                                  ▼
                 Cell A = FreeSWITCH A + Adapter A
                 Cell B = FreeSWITCH B + Adapter B
                                  │ 每通 Call 一条 Agent WebSocket
                                  ▼
                    Collection Agent（可独立多副本）
```

Scheduler 在预留时固定 `cell_id/freeswitch_instance_id/trunk_id`， dispatch、事件、媒体、挂断和 review 均沿该归属执行。一个 Cell 始终只有一个 FreeSWITCH 和一个 Adapter；K8s 使用 StatefulSet 有序扩展多个 Cell，不是多个 Adapter 共用同一 FreeSWITCH。Cell 失效后其他 Cell 只承接新 Call，不接管旧媒体，也不补发 originate。Agent 可独立多副本，但单通 WebSocket 固定在一个 Agent Pod，通话不跨 Pod 迁移。分析回传是例外：当前 Agent 使用静态 `FASTCALL_ADAPTER_INTERNAL_URL`，K8s 的共享 Adapter Service 可把请求送到任一 Cell；分析接口依据 Call/generation 在共享 MySQL 幂等落库，不保证由 Call 所属 Adapter 接收，也不能把接收节点当作媒体归属证据。

## 2. 当前内部结构

```text
src/fastcall/
├── api/
│   ├── openapi/outbound.py          # 客户任务接口
│   ├── adminapi/calls.py            # Admin 查询、reset、review 代理
│   ├── console/                     # Console、Session v3、Tenant/凭据/Trunk 管理
│   ├── management.py、resolve.py    # Robot 管理与内部 Resolve
│   ├── health.py
│   ├── dependencies.py              # 认证与能力注入，不创建具体 DAO/crypto
│   ├── errors.py、requests.py、responses.py
│   └── routes.py                    # 控制面路由集合
├── application/
│   ├── outbound_tasks.py            # 创建、名单、启动、暂停、恢复
│   ├── task_control.py              # 取消事务与挂断通知
│   ├── scheduler.py                 # 调度工作流
│   ├── webhooks.py、webhook_delivery.py
│   ├── callback_admin.py            # 回调地址/密钥/测试/投递查询用例
│   ├── tenancy.py、tenant_admin.py、credentials.py、credential_admin.py
│   ├── trunk_admin.py
│   ├── event_worker.py
│   ├── outbound_queries.py
│   ├── robot_apps.py、publication.py、resolve.py、validation.py  # Robot 管理与独立共享额度
│   └── voice_test.py
├── domain/                          # Robot Config、变量、号码、校验和 diff
├── infrastructure/
│   ├── scheduler_repository.py      # 调度工作流 DAO 与调度子类
│   ├── query_repository.py、task_control_repository.py
│   ├── webhook_repository.py、event_worker_repository.py
│   ├── callback_repository.py
│   ├── repositories.py              # Robot 管理 DAO
│   ├── dispatch_client.py            # Adapter dispatch Gateway
│   ├── cell_router.py                # dispatch/hangup/review 的 Call→Cell 路由
│   ├── hangup_client.py、review_client.py
│   ├── database.py                  # 完整 schema 启动校验
│   ├── security.py                  # 环境配置到 core crypto 的工厂
│   ├── webhooks/security.py         # HTTPS/HMAC/DNS/IP 安全投递
│   └── unit_of_work.py              # 控制面 UOW 组合
├── capabilities/、console/、migrations/
├── main.py                          # 应用工厂与控制面组合根
├── local_main.py                    # 本地聚合进程
├── scheduler_main.py、webhook_main.py
└── settings.py
```

`fastcall/infrastructure/freeswitch/` 和 `fastcall/api/internal/` 中的空遗留目录不代表 Adapter 能力；实际电话运行代码在 `fastcall_adapter`。

## 3. 启动入口与部署

| 场景 | 入口 |
|---|---|
| 生产 API | `fastcall.main:app` |
| 生产 Scheduler | `python -m fastcall.scheduler_main` |
| 生产 Webhook | `python -m fastcall.webhook_main` |
| 本地聚合 | `python -m fastcall.local_main` |

本地聚合使用同一事件循环；任一组件退出或失败时，后台组件被取消并回收，Uvicorn 通过 `should_exit` 正常关闭。不得与独立 Scheduler/Webhook Worker 双跑。

生产 Scheduler/Webhook 使用 `FASTCALL_IMAGE`，Adapter 使用 `FASTCALL_ADAPTER_IMAGE`。生产不使用本地聚合入口。Fast-Call 镜像使用 `requirements-fastcall.txt` 只安装控制面与 core 的实际依赖，不携带 Agent 专用 Provider、RNNoise 或 Pipecat 依赖。

## 4. 外部接口

### Open API

主要路径：

```text
PUT  /openapi/v1/outbound-tasks/{customer_task_id}
POST /openapi/v1/outbound-tasks/{task_id}/contacts
GET  /openapi/v1/outbound-tasks/{task_id}
POST /openapi/v1/outbound-tasks/{task_id}/start|pause|resume|cancel
GET  /openapi/v1/outbound-tasks/{task_id}/contacts|calls
GET  /openapi/v1/task-contacts/{contact_id}
GET  /openapi/v1/calls/{call_id}
```

契约要点：客户任务 ID 幂等创建；任务启动固定 Robot 版本；名单启动后不可改；分页使用绑定过滤条件的 keyset cursor；完整号码和变量不出现在响应中。

Task 额度模式为 `task/app`：存量任务及显式提交 `max_concurrent_calls/calls_per_minute` 的旧客户端保持 `task` 模式；两个字段同时省略时创建 `app` 模式，要求 App 已配置共享额度。两个字段不能只传一个，也不接受显式 null。`app` 模式的旧字段为 null，响应以 `effective_quota.source=app` 和 App 当前值为准；`task` 模式继续使用原数值。幂等比较包含模式与 Task 存储值，不包含后续变化的 App 有效值。

### Admin 与 review 代理

- Admin 查询和 delivery reset 由控制面 Service/DAO 处理。Tenant 启用后，delivery reset 必须经过 Session 或 Tenant-bound credential 的 scope 校验；旧部署级 Admin Token 仅兼容 default Tenant，内部 Admin review 的跨 Tenant 能力不自动延伸到 reset。
- 每个 Tenant 最多一个 active 主 Token（`kind=tenant`），同时覆盖 Robot management 与外呼 OpenAPI。哈希用于认证，SecretCodec 密文用于 owner/admin 随时复制；创建、轮换、复制响应均 `Cache-Control: no-store`，轮换先撤销旧值再写新值，管理动作写审计。环境 Token 不再自动入库或绕过主 Token。`scripts/sip_quickstart.py` 与 `scripts/sip_trunk_acceptance.py` 优先使用进程显式 Token；未显式设置时通过运行中的 FastCall 容器读取 `tenant_default` 当前主 Token，环境文件只作后备，因此轮换后无需再同步旧环境 Token。非默认 Tenant 必须显式提供其主 Token。Webhook 签名密钥按 Tenant 加密保存（SecretCodec + AAD=`tenant:{tenant_id}:webhook-secret`），owner/admin 在 Console 生成或轮换，明文只显示一次；旧 env secret 与 `secret_ref` 绑定模型已移除。
- `POST /adminapi/v1/calls/{call_id}/review` 保留控制面地址，但只做认证和固定 Adapter 上游代理。
- 代理转发 payload 和 actor，不透出上游地址，不跟随重定向，不在控制面操作 review 数据库事务。
- Adapter 超时/网络错误映射为结构化 504/502；其他响应状态和 body 保持。

## 5. 内部主流程

### 5.1 任务与调度

1. `OutboundTasksUseCase` 校验配置、号码和变量；任务不再携带任何回调字段。
2. 启动时 Resolve 当前发布版本并保存 `robot_version_id/config_hash`。
3. `DialScheduler` 恢复过期预留、提升到期任务和重试、选择到期联系人。
4. 调度 DAO 在同一事务中检查 Tenant 状态、App 归属/启停及可选共享并发/CPM、目的地覆盖、Trunk/grant 健康与容量、时间窗、共享/专属禁呼和全局/Task/线路速率并预留 Call；重叠或相同 prefix 的线路可组成候选池，reserve 后 Cell+Trunk 固定。候选 Cell 必须 enabled、dispatch URL 合法、心跳在 `FASTCALL_CELL_STALE_SECONDS` 内且容量可用；只有与 Cell 当前 incarnation/registration epoch 匹配的 Trunk 健康行参与选路。Cell 容量按本 Cell 活动 Call 聚合，Trunk/Grant 容量仍是跨 Cell 全局额度。
5. `AdapterDispatchClient` 经 `CellAdapterRouter` 按 Call 归属请求 Adapter dispatch，hangup/review 使用同一路由；Scheduler 不持有 originate 权限。授权前失败释放后可重选；pending failover 由 Scheduler 创建唯一子 Call，普通业务重试与线路切换分别计次。

调度专用方法留在 Fast-Call：`list_due`、重试提升、`reserve_dialable` 等。core 的共享 Call 操作不包含这些工作流。共享的未授权释放由 `ReleaseUnauthorizedReservationUseCase` 处理；任务已取消时进入 cancelled 终态而非重新 pending。

### 5.1.1 任务完成、deadline 与在途看门狗

`DialScheduler.scan_once` 每轮按固定顺序执行：恢复过期预留 → 完成扫描 → deadline 处理 → 看门狗 → 正常派发。过期预留先读取候选列表，再逐 Call 使用全新 UOW 独立提交；单条失败只回滚该条并记录日志，不阻塞其他恢复，也不释放已授权 Call。

- **联系人解密隔离**：单条联系人出现 `DECRYPTION_FAILED` 时，不创建 Call；在同一事务中写入 `failed/DECRYPTION_FAILED`、结果版本和首次终态 `contact.completed`，随后继续其他任务，下一轮可选择同任务的下一联系人。没有其他待处理联系人时同时完成任务；密钥不可用、数据库故障等其他异常仍向上抛出，不伪装为联系人业务失败。
- **完成扫描**：`SqlAlchemySchedulerRepository.list_completable_tasks` 用 `NOT EXISTS（未完成联系人）` 选出 running 候选任务，幂等调用 `CompleteTaskUseCase`，进入 completed 并产生 `task.completed` webhook。完成判定不再依赖"必须有通话收尾事件"。
- **deadline（drain + grace）**：`scheduled_end_at` 到期后 `reserve_dialable` 停止新拨号、重试不再产生；在途通话自然结束后由完成扫描收尾。超过 `deadline + 600s` 宽限仍未结束时，调用 `CancelTaskUseCase` 强制终止，`reason=TASK_DEADLINE_EXCEEDED`（写入 `task.cancelled` webhook payload），挂断只写 `call.hangup_requested` 持久化队列，扫描循环不做网络调用。running 与 paused 任务均纳入到期检查。
- **在途看门狗（两阶段）**：`list_stale_active_calls` 按阶段计时——dialing/ringing 用 `dialing_at/ringing_at`（默认 300s）、answered 用 `answered_at`（600s）、talking 用 `conversation_started_at`（3600s），不统一使用 `created_at`，避免误杀正常通话。超时先写**版本化**挂断事件 `call.hangup_requested:watchdog:{call_id}:{state_version}`（带 `observed_status` 与 `expected_state_version`)。超过 `timeout + 120s` 后仍只能等待 Adapter 确认通道终止，不得仅凭事件存在强制 `failed/WATCHDOG_TIMEOUT`；通道仍存活或状态未知时保持 Contact 活动关系和容量并持续告警。每批最多 50 条；`checking` 归 Adapter 独占，`unknown` 不自动关闭。
- **挂断状态栅栏**：Adapter 的 `ReconcileHangupsUseCase` 对看门狗指令先 `get_for_update` 持 Call 行锁，再核对 `observed_status/expected_state_version`；状态已推进（如 ringing 恢复 talking）则标记 `stale` 并丢弃，不执行 `kill_channel`。行锁覆盖状态检查到实际挂断的竞态窗口。deadline/人工取消不携带该栅栏。

### 5.2 取消

`CancelTaskUseCase` 的顺序：

1. 按期望版本取消 Task。
2. pending Contact 直接取消并生成相应 Outbox。
3. 活动 Call 先锁定；未授权 reserved 直接终态化并写联系人 Outbox。
4. 其余需要挂断的 Call 写 `call.hangup_requested`。
5. 一次提交取消事务。
6. 即时 Adapter 通知使用最多 10 个并发和 10 秒总截止时间；失败只告警并由对账兜底。
7. 返回既有取消成功响应；相同旧版本的重复请求仍按原版本冲突处理。

### 5.3 Webhook

- **多地址 fan-out（2026-12 起）**：每个事件按 Tenant 全部 active `webhook_endpoint` 各写一条 delivery，独立重试、互不影响；幂等键为 `(endpoint_id, event_id)`，公开 event_id 各地址相同。地址软删除时取消其 pending 投递，Worker 发送前复查 active。
- **合并单条通知**：`contact.completed` 每通电话每地址恰好一条。未接听立即发送；已接听进入最多 60 秒分析等待（独立 `waiting_analysis/analysis_wait_until/analysis_ready_at` 状态，等待不计投递次数）；Agent 分析回传后提前唤醒并合并 `analysis` 块；超时降级为无分析发送且不再补发。`analysis_status` 区分 `not_applicable/ready/timed_out`。
- **payload 冻结**：首次发送前物化分析并冻结 body，重试与手动重投永远使用同一 event_id 和同一 payload；每次投递生成新 timestamp 并重新计算签名。
- **Worker**：密钥按 `delivery.tenant_id` 从 DB 解密（AAD 与生成/测试路径一致），逐条处理并保留过期租约恢复；body 与 `X-FastCall-Event-Type` 头同时携带 event_type，body 为权威。
- **多实例领取**：每次只领取一条 Delivery，使用不超过 64 字符的独立 attempt owner 和 60 秒租约；MySQL 使用 `FOR UPDATE SKIP LOCKED` 避免 Worker 间等待同一行。endpoint 校验和 analysis payload 冻结与领取在同一事务提交后才发送 HTTP，崩溃重试不得改变 body。完成或重试前锁行并重新读取 owner/status，旧 attempt 被新 Worker 接管后不得覆盖结果；提交前异常也在同一事务落 retry/failed，避免队首忙循环。
- **投递边界**：DNS 解析最多 5 秒，HTTP connect/write/read 沿用独立超时；请求头同时包含 `X-FastCall-Event-Id` 和 `Idempotency-Key`。对外仍是 at-least-once，接收端必须按 event ID 幂等。
- `FASTCALL_WEBHOOK_ENABLE_RESULT_CHANGED` 默认 false，行为不变。
- **对业务系统推送的回调共 4 种**：`contact.completed`（含可选 AI 分析块）、`contact.result_changed`、`task.completed`、`task.cancelled`。事件间不保证顺序（`task.completed` 可能早于最后一条联系人通知最多 60 秒），接收端按 revision 应用、按 event_id 幂等。`call.hangup_requested` 等为内部事件，不对外推送。
- **测试回调**：Console 同步直发（复用同一 SecureWebhookSender/CallbackPolicy/租户密钥），合成 `webhook.test` 事件（不伪装真实业务事件）；DB 行锁原子限流（5 秒冷却、10 分钟 5 次），返回 test_event_id/HTTP 状态/耗时/稳定错误码，不写 delivery 表、不计入统计。

### 5.3.1 回调管理接口（Console BFF）

```text
GET    /callback/overview                # 地址列表 + 密钥状态 + 失败/待重试计数
POST   /callback/endpoints               # 添加地址（https、无 userinfo/fragment，admin+CSRF）
DELETE /callback/endpoints/{id}          # 软删除并取消 pending 投递
POST   /callback/secret                  # 生成/轮换密钥，明文仅本次返回（no-store）
POST   /callback/endpoints/{id}/test     # 同步测试发送
GET    /callback/issues                  # 最近失败/待重试列表（含排查提示数据）
GET    /outbound-tasks/{id}/webhook-deliveries
POST   /webhook-deliveries/{id}/reset    # 仅 failed，沿用原 event_id/payload
```

### 5.3.2 SIP 供应商管理（2026-12 起）

- `sip_trunk` 直接保存接入参数：`host/port/transport/outbound_proxy/auth_realm/from_domain/register/sip_username/from_user/caller_id_in_from/outbound_plus_replacement`；`sip_trunk_secret` 一对一保存密码密文（AES-GCM + AAD=`sip_trunk_secret:{trunk_id}:password`），只重置不回显。
- 三种认证形态：账号密码注册（如 12voip）、纯 IP 白名单（register=false 无凭据）、免注册 + digest 认证（register=false 有凭据）。`outbound_plus_replacement` 仅在 Adapter originate 前替换被叫前导 `+`（如 `00`），路由仍按原始 E.164。
- 可选路由/身份配置相互独立：信令路由为 `outbound_proxy`，缺省为 `host:port`；鉴权域为 `auth_realm or host`；主叫域为 `from_domain or host`。代理可写 DNS 名或 IPv4，并可省略端口使用 `port`；鉴权域和主叫域不接受端口。Console 高级选项可填写或用空字符串清除，清除后保存为 NULL。普通/SRV 供应商三项留空即保持原行为；只有供应商明确要求时才固定代理，不把代理 IP 用作鉴权域或主叫域，也不全局关闭 SRV。
- **三 revision**：`state_version` 仅乐观锁；`config_revision` 仅在 Gateway 配置字段或密码变化时递增；Adapter 回写 `applied_config_revision`，健康探测回写 `health_observed_config_revision`。enable/drain/disable 不动 config_revision；启用要求已应用、双 revision 匹配且健康新鲜（后端强制）。
- 线路 Code 自动生成（`trunk-<12hex>`），不在表单暴露；trunk/grant 全部管理动作写审计。

### 5.4 控制台任务创建与工单导入

- Console BFF 新增 `POST /console/api/v1/outbound-tasks`（multipart：任务字段 + 工单文件）与 `POST /console/api/v1/outbound-tasks/import-preview`（只预检不落库）。
- 只允许已发布且启用的机器人；变量定义取**当前发布版本**（不是草稿），与启动时 Resolve 的口径一致。
- `application/contact_import.py` 负责解析与预检：CSV（先 UTF-8-SIG、再 GB18030）与 XLSX（openpyxl `read_only/data_only`）；保留列 `phone`、`customer_contact_id`；其余列即机器人变量 key；未知/重复/空表头、缺 phone 列直接报错；行级错误带行号/列/错误码；变量显式类型转换后走 `validate_contact_variables`（默认值生效）；全文件重复号码与工单号检测；单文件 500 行上限。号码优先按 E.164 校验；无 `+` 的纯数字若已包含默认国家码且构成有效 E.164，也按国际号码接受，无法判断地区的本地号码仍要求显式 `+`。
- `OutboundTasksUseCase.create_with_contacts` 以 `commit=False` 串起创建与导入，单事务提交，失败整体回滚。任务创建（Console 与 OpenAPI）均不再接受 `callback_url/callback_secret_ref`；回调统一按 Tenant 地址广播。
- 前端 `/tasks/new` 向导：基本信息、起止时间（立即/预约）、模板下载（按发布版变量生成）、上传预检预览（行数/错误/重复/脱敏样例）、高级参数；创建后进详情页手动启动。

## 6. 事务与依赖规则

- `SqlAlchemyUnitOfWork` 组合 core 共享 DAO、Robot DAO 和控制面专用 DAO。
- UOW 与全部 DAO 共享一个 SQLAlchemy Session。
- 最外层 Service/Worker 提交或回滚；Controller 不调用事务方法。
- 查询不提交；DAO 不调用 Service，不决定业务结果。
- `main.py` 装配 Database、UOW factory、crypto、Adapter clients 和应用能力。
- 控制面只依赖 `fastcall_core`，不 import `fastcall_adapter` 或 `collection_agents`。

## 7. 配置与数据所有权

配置统一使用 `FASTCALL_*`（通用 `DATABASE_URL` 除外）。Adapter 地址使用 `FASTCALL_ADAPTER_INTERNAL_URL`，Agent 地址使用 `COLLECTION_AGENT_WS_URL` 和 `COLLECTION_AGENT_HTTP_URL`。`FASTCALL_TENANT_RBAC_ENABLED` 控制 Session v3 与 membership 授权；额外 Tenant 创建默认 disabled，只可在测试或服务端 allowlist 灰度；Tenant code 由系统生成（`tenant-<uuid>`），不开放填写。拨号统一按 DB 线路与租户额度选路，`FASTCALL_AUTO_ROUTING_ENABLED` 及旧 env/inventory 网关配置已移除。Mock 配置和入口已移除；SIP 是当前唯一电话运行能力，`FASTCALL_SIP_ENABLED=false` 会拒绝启动。

控制面启动要求 MySQL PyMySQL URL、七种互不相同的 API/内部 token，以及 Console actor、密码哈希和至少 32 字符 session secret。还必须提供 `FASTCALL_ENCRYPTION_KEYS_JSON`、`FASTCALL_ENCRYPTION_ACTIVE_VERSION`、`FASTCALL_HMAC_KEYS_JSON`、`FASTCALL_HMAC_ACTIVE_VERSION`。仅配置外呼 Open API 凭据不足以启动完整控制面。

Fast-Call 当前 schema 由 `deploy/mysql/fastcall_current_schema.sql` 提供，包含 Organization/Tenant/membership、credential、Webhook endpoint/secret/delivery、Trunk 接入参数/secret/grant/health、App 可选共享额度、归属与 route failover 字段。开发库升级脚本：`fastcall_provider_upgrade.sql`（供应商管理）、`fastcall_callback_upgrade.sql`（回调管理）、`fastcall_app_quota_upgrade.sql`（App 共享额度）、`fastcall_app_only_quota_upgrade.sql`（Task `quota_mode`、旧额度 nullable 与 CHECK）、`fastcall_call_history_upgrade.sql`（Tenant 通话历史索引）、`adapter_owner_upgrade.sql`（Cell 内 owner epoch/lease/originate deadline）、`adapter_cell_upgrade.sql`（默认 Cell 与 FreeSWITCH incarnation）、`adapter_cell_trunk_upgrade.sql`（Cell+Trunk 复合健康键、当前 writer 元组和双外键）、`adapter_cell_lifecycle_upgrade.sql`（与人工状态分离的 lifecycle drain 字段）、`fastcall_trunk_routing_upgrade.sql`（可空信令代理、鉴权域和主叫域）。

应用-only 上线先执行 DDL，再部署 Adapter，最后部署 Fastcall API/Scheduler；全部组件支持 `quota_mode` 前不得创建 `app` 模式 Task。

Trunk 路由/身份字段上线同样必须先执行 `fastcall_trunk_routing_upgrade.sql`，再把**全部 Cell 的 Adapter** 升级到支持新字段的版本并确认既有配置收敛，之后才能升级 Fastcall API/Console 或开始配置三个新字段。旧 Adapter 不识别新列，混合版本期间若提前修改配置，可能把未渲染的新 revision 错标为 applied。回滚旧二进制前必须先用新版本清空三个字段，等待全部 Cell applied 且健康，再回滚；不得在新二进制运行期间删除这些列。存在非终态 `app` 模式 Task 时禁止回滚到不识别该模式的旧二进制，避免旧版本把 NULL 当作 Task 数值或重新叠加任务容量。旧模式 Task 在新组件上继续保持原语义。全新数据库直接导入该文件；启动时检查实际必需表和关键字段，不依赖 Alembic 或版本表。前 Tenant 旧库必须备份后显式执行 `deploy/mysql/fastcall_tenant_upgrade.sql`，不做启动时自动迁移；业务测试仍必须使用独立数据库。

## 8. 测试与修改指引

主要测试：

- `tests/unit/fastcall/`：API、任务、调度、Webhook、Console、启动。
- `tests/unit/architecture/`：包边界、路由集合、事务所有权、UOW 不变量。
- `tests/integration/test_outbound_e2e`：跨模块模拟闭环。
- `tests/integration/fastcall_mysql/`：真实 MySQL，仅允许独立测试库。

修改公开 API 时同步更新业务契约、总览和本分册。新增控制面 DAO 不得泄入 core；新增 Adapter 行为不得通过控制面直接操作 FreeSWITCH。

## 9. Robot Config 配置与版本契约

### 9.1 配置内容与 Runtime

配置契约版本为 `robot-app/v1`，一个应用版本保存一份完整 JSON。主要配置块包括：

- `app`：应用标识、名称和启用状态。
- `prompt`：系统 Prompt 和变量引用。
- `variables`：变量 key、类型、必填、敏感、长度、默认值等。
- `asr`：Deepgram Provider、模型、语言、采样率和 interim 行为。
- `llm`：Provider、模型、temperature、上下文轮次、max tokens、top_p、超时等。
- `tts`：Cartesia 模型、voice_id、语言、语速、音量、采样率和编码。
- `flow`：欢迎、结束、无响应、语音信箱及完整子字段。
- `call_policy`：打断和最大通话时长。

发布版本只保存变量定义，不保存真实姓名、金额等通话变量值；实际值由每次请求传入。Flow 和其他已知/未知子字段必须完整保存，不能仅保存页面展示的少数字段。Provider 密钥只存在于 Agent 部署环境，不进入配置 JSON、管理响应或审计。

当前第一阶段管理 Standard；Realtime 可识别和编辑草稿，但在远程 Adapter 启用前不得发布，不能提供“看似可用”的发布入口。

### 9.2 草稿、版本和发布

- 草稿每次保存携带旧 `draft_revision`，不匹配返回 `409 DRAFT_REVISION_CONFLICT`，禁止自动覆盖。
- Validate 返回结构化错误、警告和配置哈希。
- Publish 在同一事务中重新校验 revision、Runtime、配置和哈希，按 `(app_id, config_hash)` 幂等获取或创建不可变版本，再更新 Release 指针。
- 版本创建后不可修改；`(app_id, version_no)` 唯一。`source_draft_revision` 仅用于来源追溯和查询索引，不承担发布幂等；发布幂等以 `(app_id, config_hash)` 为准。
- 回滚只修改 Release 指针，不修改草稿、不创建版本，也不按当前能力目录重新校验历史版本。
- 能力禁用或 deprecated 后，历史版本仍可按固定 `runtime_engine/runtime_adapter/runtime_catalog_version` Resolve。

当前设计不引入多环境 Release 模型或跨环境复用规则。Robot 停用会阻止新 Resolve、新预留和新 dispatch；已授权或正在进行的 Call 不因后续停用而中断，继续使用启动时固定的版本。

### 9.3 Resolve 与精确版本

当前 Release Resolve 读取应用启停状态、Release 和版本内容；未发布或停用统一返回 `RESOLVE_FAILED`，不向调用方泄露 API Key。

Fast-Call Claim 使用 `ResolveExactVersionUseCase` 按固定 `robot_app_version_id` 读取，不与当前 Release 或最新能力目录混合。控制台 Voice Test 的内存 Session 不复用外呼 Claim 配置。

## 10. Console BFF、认证与静态托管

### 10.1 同进程 BFF

Console 使用 React SPA + 同源 FastAPI BFF，BFF 直接调用现有 Application Use Cases，不通过 HTTP 回环，也不持有 Management/Resolve Token。现有 Token 管理 API 继续服务受信任的自动化调用，与浏览器 BFF 共享业务逻辑。

App 可通过 `PUT /console/api/v1/robot-apps/{app_id}/quota` 配置可选共享并发与 CPM，由当前 Tenant admin + CSRF 修改，使用独立 `quota_version` 乐观锁并写审计。新建、复制和存量 App 默认均为 NULL，管理员显式保存后才生效；两个值可同时改回 NULL 以停用，但存在非终态 `quota_mode=app` Task 时返回 `APP_QUOTA_IN_USE`。额度不属于草稿或发布版本，正常拨号推进 App pacing 不改变 `quota_version/draft_revision`。

Console 新建 Task 不再填写并发或 CPM，只创建应用-only Task；未配置 App 额度时不能创建。任务详情展示 `effective_quota`，并区分应用共享与历史 Task 来源。

主要同源接口覆盖 login/logout/session、capabilities、应用列表、草稿、启停、Validate、Publish、版本、Diff 和 Rollback；不向浏览器提供 Resolve 路由。

Console 现已增加任务列表/详情、联系人、Call、启动/暂停/恢复/取消，以及 Agent 记录读取、全局汇总、按天聚合和 facet 的同源 BFF。任务与 Call 使用显式脱敏 DTO；Agent 数据由 `AgentReportClient` 通过 `COLLECTION_AGENT_HTTP_URL` 和 Agent 内部 Bearer 凭据读取，浏览器不接触内部 Token 或 Agent 数据库。主 Call、Agent 记录与历史对话在页面独立加载，Agent 404、超时和不可用分别映射，不掩盖电话事实。原始 transcript 仅 owner/admin/operator 可读，viewer 返回明确 403；成功读取只审计 Call ID、actor、记录数和截断状态，不写正文，响应 `Cache-Control: no-store`。

### 10.2 浏览器认证

- 登录成功后设置带过期时间的 HttpOnly Session Cookie；`SameSite=Lax`，生产必须 `Secure`。
- 写请求要求自定义 CSRF Header，登录接口除外。
- actor 由服务端 Session 取得，浏览器不能通过 `X-Actor-Id` 冒充。
- Session 和浏览器存储不保存内部 Token 或配置草稿。
- 未认证返回 401，CSRF 失败返回 403。
- 单管理员配置为 `FASTCALL_CONSOLE_ADMIN_ACTOR_ID`、`FASTCALL_CONSOLE_ADMIN_PASSWORD_HASH`、`FASTCALL_CONSOLE_SESSION_SECRET`；只保存密码哈希，后续可用 SSO 替换认证适配器。

**账号、Organization 与 Tenant（2026-12 起）**：

- 产品是**账号创建制**，不是邀请制。`POST /users` 只创建 `console_user` 并返回一次初始密码，不授予任何 membership；`POST /tenant-members` 只把已有账号加入当前 Tenant；`POST /organization-owners/{user_id}` 独立分配 owner。旧 `/users/invite` 仅为兼容保留。
- owner 可通过 `PUT /tenants/{tenant_id}/status` 停用/恢复 Tenant。停用操作按 Organization → Tenant 锁序串行并保护最后一个 active Tenant；owner 的 Tenant 列表保留 disabled 记录用于恢复，普通成员只看到 active membership。
- `console_user` 只承担全局身份、密码、账号状态和 `auth_version`。Tenant admin 只能管理本 Tenant membership，不能重置他人密码或停用全局账号；最后一名 active Organization owner 的移除、停用和 membership 变更都在锁内按 Organization membership 计数保护。
- 新建账号（全局创建或「新建账号并加入」）的初始密码只显示一次，Console 统一用 Modal 弹窗展示并提供复制；遗失只能重置密码。
- Session token v3 携带 `sub`、`av` 和 active Tenant。每个请求重新校验账号、Organization owner membership 或 Tenant membership；移除/停用 membership 后旧 Session 立即失去该 Tenant 权限。owner 可切换任意 active Tenant，普通成员只能切换已加入 Tenant。
- 普通账号同一时间最多一条 active Tenant membership，角色为 `admin/operator/viewer`；owner 是独立 Organization 角色，可跨 Tenant。owner 可原子创建账号并加入、显式分配/转移，转移复用历史 membership 并递增 `auth_version`；前端收到 401 后清除 Cookie 并重新登录。FastAPI 依赖分层：读接口用 `console_session`，业务写按 operator/admin/owner 依赖收敛；所有资源读取和修改仍必须带当前 Tenant scope。
- 登录统一报"账号或密码错误"，不存在账号也执行 dummy PBKDF2 校验；`LoginRateLimiter` 按 IP+邮箱做 15 分钟 5 次失败的单实例内存限流；登录成功换发全新 session 与 CSRF。
- 初始化：`seed_console_owner` 在空表时把环境变量管理员迁为首位 owner；`seed_default_tenancy` 建立固定 `org_default/tenant_default` 并迁移旧角色。启用 Tenant RBAC 后，旧全局角色不再作为授权依据，环境变量也不再作为登录回退。
- WebSocket（语音测试）在 accept 前完成 `authenticate_token` 活性与当前 Tenant 校验；配置 `FASTCALL_CONSOLE_ORIGIN` 后额外校验 Origin。

### 10.3 编辑器与版本管理

- 应用列表支持新建、搜索、启停和状态摘要；停用需确认，提示只影响新 Resolve。
- 编辑页按 Prompt、变量、Runtime、Flow、通话策略分段；结构化表单与完整 JSON 高级编辑共享同一草稿，切换不得丢失未知子字段。
- 保存始终提交完整配置和 revision；冲突时允许查看或重新基于最新草稿编辑，不自动覆盖。
- 历史版本在同一编辑器中只读展示；返回当前草稿时恢复之前编辑状态，回滚不覆盖当前草稿。
- 发布前调用 Validate；重复发布返回已有版本。
- Prompt/Flow 按纯文本渲染，不使用 `dangerouslySetInnerHTML`。

### 10.4 静态资源与单镜像

- `/console/api/v1` 先处理 BFF，`/console/assets` 提供哈希静态资源，`/console/{path:path}` 做 SPA fallback。
- API 404 必须返回 JSON，不能被 SPA fallback 捕获。
- 带哈希的 JS/CSS 长期缓存，`index.html` 使用 `no-cache`；不启用 Service Worker。
- Node 只用于 Docker 构建阶段，生产只有 FastAPI 一个进程和端口 8766，不运行 Vite/Node 服务，不增加前端 Deployment。
- 生产启动检查 `console/dist` 存在；构建产物不手工修改。

## 11. Review 请求与审计约束

Admin review 请求字段：

```json
{
  "expected_state_version": 7,
  "resolution": "failed",
  "result_code": "CONFIRMED_NOT_DIALED",
  "evidence_type": "CDR_AND_CHANNEL_SCAN",
  "evidence_ref": "artifact-001",
  "note": "No originated channel found",
  "force_release": false
}
```

- `resolution` 支持 `restore_active/succeeded/failed`；`unknown` 只能修正终态，不能重新激活或隐式重拨。
- 活动通道需要结束时先对实际 `freeswitch_uuid` 执行挂断并等待终态，强制释放必须带 `force_release=true` 和证据。
- 期望版本、证据、说明和操作者身份必须明确，actor 长度不得超过数据库字段限制。

Robot 版本和配置审计只追加，不允许 UPDATE/DELETE；数据库 Trigger 是 Repository 之外的第二道约束。审计仅保存操作标识、对象、版本 ID、哈希和非敏感摘要，不记录 API Key、完整 Prompt、真实通话变量或被叫号码。

## 12. 命名与兼容约定

- 控制面镜像为 `deploy/Dockerfile-fastcall`，控制面部署为 `deploy/k8s/fastcall-api-deploy.yaml`；当前 schema 快照为 `deploy/mysql/fastcall_current_schema.sql`。
- `FASTCALL_IMAGE`、`FASTCALL_ADAPTER_IMAGE` 和 `COLLECTION_AGENT_IMAGE` 分别对应三个独立镜像。
- 配置统一使用 `FASTCALL_*`（通用 `DATABASE_URL` 除外），不再读取旧 `ROBOT_CONFIG_*` 环境变量。
- 不再要求或维护 `robot_config_alembic_version`；既有库若含该历史表，不影响运行，也不再参与启动校验。
- Kubernetes 使用 `fastcall-api` 和 `fastcall-secret`。上线新名称前需创建对应 Secret，并确认原 `robot-config-service` 的 DNS/调用方已完成迁移；不得只修改 Manifest 名称而忽略外部依赖。
- Console 仅接受 `fastcall_console_session`，旧 `robot_config_console_session` 不再用于认证。

## 13. Console 前端技术规范与目录规划

本节记录已经评审并实施的 Console 能力及其目标结构。任务、Call、Agent 技术报表、任务控制、任务创建、名单导入和 transcript 查看均已实现；所有实现保持第 10 节的同源 BFF、认证和静态托管契约，不增加前端 Deployment。

### 13.1 技术边界

- 沿用 React 18、React Router、TypeScript strict、Vite、Vitest、Testing Library 和原生 CSS，不新增 UI、状态管理、图表、Tailwind、React Query 或 MSW 依赖。
- 统一 Fastcall Console 和 AppShell，但不把任务、Call、Agent 报表融入 Robot 应用或做成全系统单页。Robot 是配置对象，任务、Call 和 Agent 记录是运行对象。
- 页面使用本地 `useState/useEffect` 获取数据；共享 `api/client.ts` 继续负责同源 fetch、Session 失效和 CSRF，不建立全局 store。
- 首期手动刷新，不增加 WebSocket 推送或实时大屏；不为少量路由增加 lazy-load。
- 不预建通用 DataTable、hooks、services、constants 或格式工具集合。第二个真实调用点出现后再提取共享组件或工具，语义不同的统计卡不得为了复用强行统一。
- 组件和 API 返回内容继续纯文本渲染，不使用 `dangerouslySetInnerHTML`，不在浏览器存储内部 Token、完整号码、变量、transcript 或录音。

### 13.2 路由与导航

SPA base 保持 `/console/`：

| 目标路由 | 页面 | 说明 |
|---|---|---|
| `/tasks` | 外呼任务列表 | 默认首页；状态、Robot、搜索和分页可恢复 |
| `/tasks/:taskId` | 任务详情 | 联系人、Call 记录、回调投递（failed 可重投）、只读任务配置和状态操作 |
| `/calls` | 通话记录列表 | Call ID/时间/状态、任务/结束结果五维搜索；行内右侧抽屉快速查看 |
| `/calls/:callId?record=:recordId&from=:source` | 统一 Call 详情 | 主 Call、Agent 记录与 transcript 独立加载；`record` 可选，`from=tasks|reports|calls` 与受校验 return_to 用于导航 |
| `/reports/agent` | 通话技术分析 | 当前 Tenant 汇总、垂直趋势图和每日报表；不含记录明细或 Call 搜索 |
| `/tenants` | Tenant 列表 | owner 创建、停用、恢复和进入 Tenant；服务端名称/Code 搜索、状态筛选和游标分页 |
| `/tenants/:tenantId` | Tenant 详情 | 成员、API 凭据、线路额度三个页签；owner 不计入普通成员 |
| `/trunks` | SIP 线路 | owner 管理供应商；服务端线路搜索、管理/健康筛选、游标分页和当前页 Grant 容量聚合 |
| `/callbacks` | 回调设置 | 地址列表（添加/删除/逐地址测试）、密钥生成轮换、最近问题列表、折叠接入说明 |
| `/users` | 全局账号 | owner 创建、分配/转移、重置密码；服务端账号搜索、状态筛选和游标分页 |
| `/apps` | Robot 应用列表 | 当前 Tenant 隔离；服务端名称/Code 搜索、启停/发布筛选、游标分页和全局概览 |
| `/apps/:appId/edit` | Robot 配置编辑 | 保留现有能力，应用导航保持高亮 |

- `/` 和未知路径默认跳转 `/tasks`，不改变 `/console/api/v1` 的 JSON 404。
- AppShell 使用显式路由元数据统一维护导航项、当前高亮、页面标题和面包屑，替换固定 `active` 与固定标题写法。导航按外呼运营、技术观测、Robot 配置、Tenant 管理和组织管理分组，并继续按角色过滤。
- `CommandPalette` 提供 `Ctrl/Cmd+K` 快速导航和“新建外呼任务”快捷操作；支持文本过滤、上下键、Enter、Escape、鼠标选择和焦点恢复，不改变实际路由或权限。
- 窄屏使用可关闭的移动侧栏，打开时限制主内容交互并管理焦点，关闭后恢复页面滚动和菜单按钮焦点。
- Agent 报表不另建重复的记录详情页；点击记录进入统一 Call 页并通过 `record` 选中记录。
- `record` 不存在、已不可用或请求失败时，主 Call 不受影响；默认选中首条可用记录并显示记录级错误。
- 直接打开 Call 页时提供明确回退；从任务进入时可依据主 Call 的 `task_id` 返回任务，从报表进入时返回 `/reports/agent`。不得依赖不稳定的内存页面状态才能返回。

### 13.3 前端目标目录

```text
src/fastcall/console/
├── package.json
├── vite.config.ts
├── tsconfig.json
└── src/
    ├── App.tsx                       # Session、Routes、默认路由；不另建路由框架
    ├── main.tsx
    ├── api/
    │   ├── client.ts                 # 同源 fetch、ApiError、CSRF、401 事件
    │   ├── types.ts                  # 现有类型及少量真正跨 feature 的稳定 DTO
    │   └── agentRecords.ts           # 报表与 Call 页真实复用的 Agent 记录 API
    ├── components/
    │   ├── AppShell.tsx              # 分组导航、面包屑、移动侧栏与命令面板装配
    │   ├── AppShell.css              # Shell、移动导航与命令面板样式
    │   ├── BrandMark.tsx             # 登录页与侧栏共用的品牌标识
    │   ├── CommandPalette.tsx        # Ctrl/Cmd+K 搜索、键盘导航与焦点恢复
    │   ├── ShellIcon.tsx             # 导航与命令项共享的 SVG 图标集合
    │   ├── LoginPage.tsx
    │   ├── LoginPage.css             # 独立品牌登录页样式
    │   └── ui/                       # 不预建；仅在真实复用出现后提取
    ├── features/
    │   ├── apps/                     # 保留现有应用列表
    │   ├── editor/                   # 保留现有编辑器与语音测试
    │   ├── tasks/
    │   │   ├── api.ts
    │   │   ├── types.ts
    │   │   ├── TaskListPage.tsx
    │   │   ├── TaskDetailPage.tsx
    │   │   ├── TaskActions.tsx
    │   │   ├── TaskStatsStrip.tsx
    │   │   ├── ContactTable.tsx
    │   │   ├── TaskCallTable.tsx
    │   │   ├── TaskConfigPanel.tsx
    │   │   ├── tasks.css
    │   │   └── *.test.tsx
    │   ├── calls/
    │   │   ├── api.ts
    │   │   ├── types.ts
    │   │   ├── CallDetailPage.tsx
    │   │   ├── TelephonyFacts.tsx
    │   │   ├── CallTimeline.tsx
    │   │   ├── AgentRecordPanel.tsx
    │   │   ├── calls.css
    │   │   └── *.test.tsx
    │   └── agent-reports/
    │       ├── api.ts                # 只放报表专属查询封装；记录读取复用 api/agentRecords
    │       ├── types.ts
    │       ├── AgentReportsPage.tsx
    │       ├── AgentReportFilters.tsx
    │       ├── AgentReportSummary.tsx
    │       ├── AgentTrendChart.tsx     # 通用垂直趋势面板，含 NULL 断线
    │       ├── AgentDailyTable.tsx     # 每日指标与 Provider 行展开
    │       ├── DateTimeRangePicker.tsx
    │       ├── calendar.ts
    │       ├── agent-reports.css
    │       └── *.test.tsx
    ├── utils/
    │   ├── datetime.ts               # 仅放真实共享的 UTC/本地时间处理
    │   └── numbers.ts                # 仅放真实共享的数字、时长和 USD 格式
    ├── styles/
    │   ├── tokens.css
    │   ├── experience.css            # 当前登录页、卡片、按钮和交互体验的集中增量样式
    │   └── global.css
    └── test/
        └── setup.ts
```

目录约束：

- `agent-reports` 使用完整业务名称，不使用宽泛的 `reports`，避免未来混入业务分析或 Webhook 报表。
- `AgentTechnicalRecordListItem`、`AgentTechnicalRecordDetail` 是报表和 Call 页共享的稳定契约，可放入 `api/types.ts`；任务和 Call 页面专属类型留在各自 feature。
- `calls` 不得反向 import `agent-reports` 的页面组件或私有类型；共享记录读取由 `api/agentRecords.ts` 承担，不复制两份 DTO 和请求实现。
- 单 feature 使用的格式化函数就近放置，不新建 `utils/format.ts` 杂物模块。
- `components/ui` 不作为首批文件清单；EmptyState/ErrorState 等出现第二个真实调用点后再提取。

### 13.4 页面组件与状态契约

- AppShell 本地维护命令面板和移动侧栏开关；`CommandPalette` 维护查询文本与活动选项，打开时聚焦搜索框并锁定背景滚动，关闭时恢复原焦点，不引入全局 UI store。
- `TaskListPage` 拥有筛选、列表、汇总和分页状态；当前页任务及聚合数据由 BFF 一次返回，前端不循环请求任务详情。
- `TaskDetailPage` 拥有任务、联系人、Call 和配置 Tab 状态。Tab 只组织同一任务的对象，不承担全局导航。
- `TaskActions` 根据服务端任务状态展示启动、暂停、恢复和取消；写操作携带当前 `expected_state_version` 和 CSRF，进行中禁用重复提交。
- 状态冲突或请求超时后重新读取任务，不自动覆盖、不盲目重发。取消默认 `hangup_active=true`，危险操作二次确认。
- `CallDetailPage` 分别维护主 Call 与 Agent 记录的 loading/success/empty/error 状态，不使用一个聚合 Promise 让任一侧失败拖垮整页。
- `AgentRecordPanel` 按 `call_uuid=call_id` 读取全部来源的记录，支持同 Call 多 `record_id` 和 `claim_generation`；记录缺失只表示暂无或尚未落库。
- `AgentReportsPage` 使用全局时间、Robot 和 Bot 模式筛选，不包含技术记录、精确 Call 或来源筛选。汇总带与垂直图表共享绝对时间边界，每日报表位于所有图之后。
- 趋势图包含会话量、语音信箱占比、平均 Agent 会话、平均轮次、成本、重试重连，以及单张 ASR/LLM/TTS 平均/P50/P80/P95 TTFB 分布图；没有指标切换控件。
- 所有空值显示 `—`，不得把缺失指标渲染成 0；成本显示 USD 估算和缺失计数，TTFB 显示有效轮次样本数、覆盖记录数和截断状态。

### 13.5 请求、URL 与类型规范

- feature API 使用共享 `api<T>()`，请求参数通过 `URLSearchParams` 构造；列表筛选进入 URL，筛选变化清除旧 cursor，分页和浏览器前进后退可恢复。
- 每次请求使用 `AbortController` 或等效请求序号防止慢响应覆盖新筛选；组件卸载后不再更新状态。
- API DTO 保持服务端 `snake_case` 和 UTC ISO 时间，不另建无收益的完整 ViewModel 映射；只有页面派生展示值才在组件内计算。
- 时间由浏览器本地化并明确时区；任务呼叫窗口同时保留任务自身 timezone。数字、时长和成本显式带单位。
- BI 看板使用绝对 UTC `[start,end)` 和固定 Asia/Shanghai 自然日，不提供用户时区选择。自定义日期时间最多 92 个自然日，结束时间不得晚于当前时间；手动刷新推进边界。
- 报表与统一 Call 页共享记录 DTO，但 Call 页必须按 `source=all` 查询，避免默认正式外呼筛选隐藏历史记录。

目标 Console BFF 接口：

```text
GET  /console/api/v1/outbound-tasks
GET  /console/api/v1/outbound-tasks/{task_id}
GET  /console/api/v1/outbound-tasks/{task_id}/contacts
GET  /console/api/v1/outbound-tasks/{task_id}/calls
POST /console/api/v1/outbound-tasks/{task_id}/start|pause|resume|cancel
GET  /console/api/v1/calls                         # 全局通话历史与五维搜索
GET  /console/api/v1/calls/{call_id}
GET  /console/api/v1/calls/{call_id}/transcripts   # 归属校验、角色限制、no-store
GET  /console/api/v1/agent-call-records
GET  /console/api/v1/agent-call-records/summary
GET  /console/api/v1/agent-call-records/daily
GET  /console/api/v1/agent-call-records/facets
GET  /console/api/v1/agent-call-records/{record_id}
```

GET 使用 Console Session，写操作额外要求 CSRF。Agent 记录由 Fast-Call BFF 服务端调用 Agent 内部只读 API，浏览器不接触 Agent token、内部地址或 Agent 数据库。

### 13.6 样式与视觉实现

- `tokens.css` 继续维护页面、表面、文字、边框、主色和状态色；`global.css` 只放基础元素、共享布局与已有组件。
- 新 feature 样式分别放入 `tasks.css`、`calls.css`、`agent-reports.css`，使用 `tasks-`、`calls-`、`agent-reports-` 前缀，避免继续向全局样式追加无前缀类名。现有 editor 样式不做无关重写。
- 延续内容优先：浅灰背景、白色侧栏、细边框、圆角和低饱和状态色，当前主色以紫色系为主。登录页使用独立品牌视觉、语音波形和渐变，`experience.css` 集中维护这些增量体验，避免把登录页视觉扩散成第二套业务组件体系。
- `BrandMark` 与 `ShellIcon` 统一品牌和导航 SVG 图标；按钮、卡片、Modal、Select、焦点可见状态和减少动画偏好由共享增量样式覆盖，窄屏继续响应式降级。Modal 层级高于 sticky 顶栏和侧栏；居中弹窗限制在视口高度内并内部滚动，操作区吸底，避免长 Trunk 表单无法保存。
- 当前页标题约 29px，区块标题约 13px，正文与表格以 11–13px 为主；数字右对齐，ID 使用等宽字体。
- 表格先使用语义化 HTML，不提前建立配置驱动的通用 DataTable。布局必须覆盖 1440px 桌面视口，窄屏沿用现有响应式策略，不为首期增加独立移动端应用。

### 13.7 后端配套目录

```text
src/fastcall/
├── api/console/
│   ├── routes.py                   # 现有 Robot BFF
│   ├── voice_test.py               # 现有语音测试 BFF
│   ├── outbound.py                 # 新增任务、联系人、Call BFF
│   └── agent_reports.py            # 新增 Agent 报表 BFF
├── application/outbound_queries.py # 扩展任务列表与批量聚合查询
└── infrastructure/agent_report_client.py

src/collection_agents/
├── server/report_routes.py         # 内部只读 GET，不写业务数据
└── storage/reports.py              # Agent 自有 call_record 查询与字段白名单
```

`fastcall/api/routes.py` 只负责注册新增 BFF 路由；组合根显式装配 Agent HTTP 地址和 client。不得从 WebSocket URL 推导报表地址，不新增服务或跨库查询。Agent 新字段需要同步更新当前 MySQL 快照；旧库在项目外备份并自行升级，不能依赖 `CREATE TABLE IF NOT EXISTS` 给旧表补列。

### 13.8 测试与验收

前端测试继续与组件同目录，使用 Vitest 和 Testing Library，mock feature API 或 fetch，不新增测试框架：

- 路由与 Shell：默认首页、应用导航高亮、URL 筛选恢复、非法 `record` 和返回来源；`Ctrl/Cmd+K` 开关、命令过滤与执行、Escape、移动导航焦点恢复及登录页品牌展示。
- 任务：筛选与 cursor、状态按钮、重复提交、409 刷新、取消语义和超时处理。
- BI 报表：全局 Robot/模式、测试通话不落库、日历应用与取消、昨天边界、92 日限制、空库、空样本、样本截断、成本/轮次/重连缺失、NULL 断线和长范围刻度抽样。每日总量只执行一次条件聚合，TTFB 每日最多 1000 条采样记录。
- Call：主 Call 成功/Agent 失败、主 Call 失败/Agent 成功、双侧空态及记录切换，验证两侧互不影响；使用 `source=all` 验证同一 `call_uuid` 的正式、测试和历史 NULL 来源记录均不会因报表默认过滤而消失。
- 安全：渲染内容转义，页面和浏览器存储不出现内部 Token、完整号码、变量、transcript 或录音。

每个实施阶段至少执行：

```text
cd src/fastcall/console
npm test
npm run build
```

后端同步运行 Console、Outbound、Agent 报表、路由集合和架构边界测试。最终通过真实 Fast-Call BFF 在浏览器验收“任务列表 → 任务详情 → Call 详情 → Agent 记录 → 返回来源”，并单独验证 Agent 404、超时和不可用降级；不能只以 import、编译或静态截图代替行为验收。

### 13.9 实施状态与后续顺序

1. 已实现：数据契约与当前 schema 快照，包括来源、claim generation、价格元数据、绝对时间边界和白名单 DTO。
2. 已实现：AppShell 路由元数据、任务只读列表/详情和批量聚合 BFF。
3. 已实现：Agent 只读 API、报表页、统一 Call 页及双侧独立降级。
4. 已实现：任务启动、暂停、恢复和取消；状态变更同时刷新联系人和 Call 子表。
5. 已实现：全局通话技术分析、日期时间日历、七张垂直趋势图、合并 TTFB 分布和每日报表；测试通话不写技术指标。
6. 已实现（2026-12）：任务创建与名单导入；SIP 供应商管理页；回调设置页与任务投递页签；顶栏租户切换器（统一自定义 Select 组件）、初始密码/Token 一次性 Modal。
7. 已实现：全局通话记录、五维搜索、右侧快速详情抽屉、单段历史对话与折叠技术详情；后续为回调 payload 脱敏查看抽屉。
8. 已实现（2026-12-06）：`Ctrl/Cmd+K` 命令面板与快捷新建任务、分组导航、移动侧栏焦点管理、统一品牌标识和登录页，以及 `experience.css` 的当前视觉与交互体验。
9. 已实现（2026-12-06）：Robot、全局账号、Tenant 和 SIP 线路的服务端搜索、稳定游标分页及当前页批量投影；无参数旧列表保持兼容。

### 13.10 管理列表搜索与分页

- Robot、Users、Tenant、Trunks 管理页显式传 `search`、资源筛选、`limit` 和 `cursor`；响应包含 `items/total/next_cursor`。Robot 额外返回未应用搜索和筛选的 `summary`，不能用当前页应用数替代全局概览。
- 搜索统一为大小写敏感、重音敏感的 `INSTR` 语义；MySQL 显式 `utf8mb4_bin`，SQLite 使用二进制文本语义，`%`、`_` 只按普通字符匹配，不依赖默认 collation。
- 无参数 Console `/robot-apps`、`/users`、`/tenants`、`/trunks` 继续返回原完整列表和字段。顶部 Tenant 切换器、账号分配、任务 Robot 筛选及 Management API 不依赖管理页当前页数据。
- 游标绑定资源、Tenant/Organization scope、搜索和全部筛选。Robot、Tenant、Trunk 使用现有不可变 `code` 排序；Users 保留 `created_at,id` 顺序。非法 after 或条件不匹配返回 `INVALID_CURSOR`，DAO 始终独立强制 scope。
- Robot 的 enabled/disabled/unpublished 在 SQL 层过滤；Release 与活动 Call 只批量投影当前页。Users 先分页，再批量读取当前页 Organization/Tenant membership 和 Tenant 名称，不逐账号查询。
- Trunk 搜索覆盖名称、Code、主机和前缀，可按管理状态和健康状态筛选；当前页健康、凭据和 Grant 使用固定数量批量查询。健康投影只采纳与现存 Cell 当前 incarnation/epoch 匹配的记录；可用性要求 Cell enabled、心跳与观测新鲜，任一可用 Cell 可表现为可用，apply 则保留所有当前 Cell 的 pending/failed。browse/count 不按健康行重复 Trunk。列表响应的 `allocated_concurrent_calls/allocated_calls_per_minute` 聚合同一 Organization 下当前页 Trunk 的 Grant，disabled Grant 仍占预留容量，列表不再读取全量 `/grants`。
- 前端搜索使用 300ms 防抖并跟随 URL queryKey；条件变化清空 cursor 和上一页栈。请求通过 `AbortController` 取消，写操作保持原 API、状态版本和审计，成功后刷新当前筛选结果。
- `fastcall/application/pagination.py` 共享游标编码与读取；Outbound 原有游标序列化和错误行为保持兼容。所有 browse 查询复用现有 UOW/Session，不增加隐藏提交。

## 14. 历史 Mock 数据兼容

Mock Call 功能及 `/mock-calls` 页面已移除，Robot 编辑页的草稿 Voice Test 保持独立。历史 `origin=mock_call` 记录仍可通过现有查询和报表读取；启动时保留旧 Mock 草稿取消逻辑，避免存量任务进入正式调度。
