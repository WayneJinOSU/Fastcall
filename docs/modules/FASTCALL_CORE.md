# Fast-Call Core 共享内核设计

## 1. 定位与目标

`fastcall_core` 是 Fast-Call 控制面与 Adapter 的共享 Python 库，不是运行服务。它解决的是当前真实共享：

- 同一套 Task/Contact/Call 领域状态、Tenant 归属和结果语义。
- 同一套终态、一次 route failover、任务完成、Session、Analysis 和 Outbox 事务逻辑。
- Tenant、Trunk/grant/health 的共享 ORM 与恢复探测 DAO；Organization/membership ORM 留在控制面。
- 同一套 ORM、共享 DAO、数据库连接和 UOW。
- 同一套加密/HMAC 纯能力和精确 Robot 版本读取。

core 不追求通用框架，也不表示 Fast-Call 与 Adapter 已成为完全独立的数据域。二者仍属于同一外呼业务边界。

## 2. 当前结构

- `domain/`：Task/Contact/Call 状态、Cell、时间窗、重试、路由 failover 和结果规则。
- `application/`：终态与完成、Agent Session、分析、Webhook 事件、未授权释放、精确版本读取、共享视图和锁重试。
- `infrastructure/`：共享 ORM/DAO、Core UOW、数据库连接、结果/Session/分析/版本仓储和加密/HMAC 纯能力。
- `call_results.py` 同时持有终态与任务完成事务；修改时不得拆散原子操作或改变提交顺序。

## 3. 明确不包含

- FastAPI、Uvicorn、Controller 或 Settings。
- Fast-Call Scheduler、查询、任务控制、Robot 管理发布和 Worker 工作流。
- Adapter dispatch/telephony/CallCheck、ESL 或媒体编排。
- Collection Agent Pipeline 或 Provider。
- 全局环境读取和 `from_env()`。

环境变量到 `SecretCodec`/`PhoneHmac` 的装配留在 Fast-Call/Adapter 入口工厂。`decode_keys()` 是纯解析能力，不读取环境。

## 4. 共享事务用例

### 4.1 Call 终态与任务完成

`FinalizeCallUseCase` 负责：

- 校验 Call 状态、代际、活动关系及必要版本。
- 计算重试、时间窗、技术结果和联系人状态。
- 更新 Call/Contact、重试额度、结果 revision 和首次终态 Outbox。
- 必要时完成任务并生成任务 Outbox。
- 只有原始 Q.850/SIP 白名单且未接听的明确技术故障可进入 `pending_failover`；此时不生成联系人最终 Outbox、不消耗业务 retry。Scheduler 通过唯一 `failover_from_call_id` 创建第二跳，父子归属一致、Trunk 不同且不得递归；无候选时按父结果 retry/final 收口。任何 `dial_requested_at IS NULL` 的子 Call 预授权失败统一取消预留并回普通 pending，不占业务 retry；后续使用新的首轮 route attempt，避免同一 parent 重复创建 child。

`CompleteTaskUseCase` 的完成统计是完成时快照。嵌套调用使用 `commit=False`，最外层用例只提交一次。不同来源的重复事件只记录，不重复收敛。unknown 不换线、不进入 pending failover。

### 4.2 Agent Session

`AgentSessionUseCase` 负责一次性 Claim、attached、ready、failed 和 completed：

- Claim 校验当前 Call、活动关系、失败历史和固定配置哈希；已有非零代际时拒绝第二次 Claim。
- attached/ready 持久化后才返回 ACK。
- 新 Call 的 `claim_generation` 固定为 1，不提供 pre-ready recover；历史记录仍保留原代际用于读取和幂等。
- ready 前失败可收敛 Call；ready 后仅当前代际可改变状态。
- `prepare_failed` 先校验 canonical event、当前代际和活动关系，记录事件并持久化技术失败待停止意图；通道停止后由 Adapter 完成终态。失败待停止期间的 attached/ready/completed 不得覆盖该失败。
- 电话已先终态时，迟到的 attached/ready/failed 只记录并幂等 ACK，不触碰 Contact 或新 Call；Agent completed 仍可保存分析并幂等 ACK，不重复转换。

精确版本读取通过 `pinned_versions` DAO 完成；Robot 管理和发布 DAO 留在 Fast-Call。

### 4.3 Webhook 事件 fan-out 与分析合并

- 所有对外事件只能经 `webhook_events.enqueue_event` 产生：读取 Tenant active 端点，逐端点写 delivery；body 注入 `event_type`；幂等键 `(endpoint_id, event_id)`。
- 接听电话的 `contact.completed` 置 `waiting_analysis` + `analysis_wait_until=now+60s`，`next_delivery_at` 初始为窗口终点；`SaveCallAnalysisUseCase` 在分析到达时提前唤醒（`next_delivery_at=now`、`analysis_ready_at`），无有效对话时直接按 `not_applicable` 唤醒。
- `SaveCallAnalysisUseCase` 强制 `claim_generation` 等于当前 Call 代际；`analysis_id` 相同或 version 不增时幂等返回；通过 Call 行锁串行化 upsert，避免并发重复插入。
- 新建 `outbound_call_analysis` 的主键使用 `anls_<32位小写hex>`（37 字符），不得超过当前 `varchar(40)` 主键字段；更新既有分析时保留原主键。外部 `analysis_id` 是独立的幂等字段，与数据库主键不得混用。
- Worker 在首次发送前冻结 payload（含分析白名单投影 `business_result/tags/summary/analyzed_at`），此后重试/reset 内容不变。

### 4.4 未授权预留释放

`ReleaseUnauthorizedReservationUseCase` 统一处理 Scheduler 和 Adapter 的释放：

- 正常任务确认未授权后释放并重新 pending；failover child 也回普通 pending，不再按父结果消费业务重试。
- 已取消任务使用 cancelled 终态，不让联系人重新 pending；但入口仍先强制校验 `reserved + dial_requested_at IS NULL`，取消分支不得绕过未授权栅栏。
- 保留 `state_version`、活动关系和 `dial_requested_at IS NULL` 条件；候选读取后被 Adapter 授权时拒绝释放并保留活动关系。
- 释放接收实际失败原因；App 背压保留 `APP_*`，普通过期使用 `RESERVATION_EXPIRED`。

## 5. DAO 与 UOW 规则

### 锁顺序

共享路由/终态链路按 `scheduler_state → App → Task → Contact → Cell → Tenant → Trunk → Grant → CellTrunkHealth → Call` 获取行锁。`lock_routed` 在 Contact 后先锁 Call 所属 Cell，再依次锁 Tenant 和其余路由聚合；Cell 注册与新 Trunk 的交叉状态补建也先锁 `scheduler_state`。取消流程不得提前锁 Call，再进入终态用例反向锁 Contact。FastCall/Adapter 的 MySQL 明确使用 `READ COMMITTED`，使等待 `scheduler_state` 后的配额聚合读取最新提交；聚合只读且不加行锁，避免与事件链形成 ABBA。后续修改必须保持该顺序，不得在网络调用期间扩大事务范围。

MySQL `1213/1205` 仅由 `run_with_lock_retry` 重试，每次 rollback/close 后新建 UOW，最多 3 次并带短退避与随机抖动。Scheduler 的预留/恢复段为纯数据库操作；**当前 Adapter 的授权重试段还包含 `probe_gateway()` 网络探测**，ESL originate 本身不在重试边界内。不得把该现状误写成整个授权段都是纯数据库事务，也不得把 HTTP dispatch、媒体或 originate 纳入锁重试。

### 共享 DAO

core 提供 Task/Contact/Call、事件、Outbox、结果、Session、Analysis、Robot 版本读取、blacklist 和 `scheduler_state` 的唯一共享实现。共享 Call DAO 同时提供按 `Call → Task → robot_app_id` 的 App 活动容量单查与批量聚合；不在 Call 上冗余 App ID，不持久化额度余额。

### 当前职责归属

- `list_due`、重试提升、调度筛选、`reserve_dialable` 归 Fast-Call。
- `authorize`、`acknowledge`、`mark_checking` 归 Adapter。
- 共享读取和 `release_unauthorized_reservation` 等共同操作留 core。
- 完整多表事务方法不得拆到不同 UOW。

### 三种组合

```text
Core UOW
└── 共享叶子 DAO

Fast-Call UOW(Core UOW)
└── Robot 管理 + 调度 + 查询 + 任务控制 + Worker DAO

Adapter UOW(Core UOW)
└── dispatch + telephony + hangup DAO
```

每个组合及其 DAO 共享同一个 SQLAlchemy Session。不得引入通用 BaseRepository，不得让专用 DAO 泄入 core。

## 6. Webhook 配置注入

core 不读取 `FASTCALL_WEBHOOK_ENABLE_RESULT_CHANGED`。core UOW 接收 `result_changed_enabled` 回调，默认 false。

Fast-Call/Adapter 组合根注入实际配置读取函数。终态和 review 用例只调用注入能力，因此：

- core 无环境依赖。
- 默认关闭在双方一致生效。
- 显式开启不改变 event ID、payload、revision 或事务。
- Worker 投递侧另有事件类型过滤，防止历史 pending 绕过默认关闭。

## 7. 测试与修改守则

- `tests/unit/fastcall_core/`：领域、时间窗、状态与共享逻辑。
- `tests/unit/architecture/`：core 无服务依赖、无环境读取、UOW 结构不变量。
- 控制面和 Adapter 原有用例继续覆盖共享调用方；不能只测试 core import。
- 修改终态时必须验证事务、Outbox、重复事件和重试，不得只做静态检查。
- 新增共享能力需有双方真实使用证据；否则放入实际所属包。
- core 不得 import `fastcall`、`fastcall_adapter` 或 `collection_agents`。

## 8. 状态机与结果语义

### 8.1 状态和容量

状态集合以 `domain/outbound_tasks.py` 和 `domain/calls.py` 为准：

- Task：`draft/scheduled/running/paused/completed/cancelled`。
- Contact：`pending/calling/waiting_retry/pending_failover/succeeded/failed/unknown/cancelled`。
- Call：主链路为 `reserved → dialing → ringing → answered → talking`，并有 `checking/unknown/succeeded/failed/cancelled`。`reserved` 也可直接进入 `checking` 或终态，`checking` 在证据充分时可回到 `answered`；不能用一个简单箭头图排除这些路径。

- `reserved` 占容量但未授权拨号；只有确认 `dial_requested_at IS NULL` 才能回收。
- `answered` 表示已接听但 Agent 未 ready；`talking` 要求 `session_ready_at` 非空。
- 活动容量状态为 `reserved/dialing/ringing/answered/talking/checking/unknown`。
- `unknown` 保留 `contact.active_call_id` 和容量，不阻塞 Task completed，但需要可靠终态或 review 释放。
- Webhook 投递失败不改变 Task/Contact/Call 状态。

技术成功要求电话接听、当前代际 ready 已持久化并 ACK，以及正常挂断、结束语、无响应策略、语音信箱或最大时长结束。ready 前用户挂断为 `AGENT_READY_TIMEOUT`；ready 后普通用户挂断可为 `USER_HANGUP` 成功。Agent 断连、媒体异常和已转化为技术失败意图的 Provider 异常优先于普通挂机原因。**当前已知缺口**：Standard 链路的单次 LLM 请求错误（例如 Azure 401）可能只形成 Pipecat `ErrorFrame`，未转成上述技术失败意图；后续静态无响应话术与挂断仍可能把零 LLM 轮次的 Call 收敛为成功。该行为不是成功语义原则，验收必须同时检查有效 LLM 轮次和 Provider 错误日志。

### 8.2 标识与计次

- `task_id/contact_id/call_id` 是内部主键；`customer_task_id/customer_contact_id` 是客户幂等标识。
- `call_id` 同时用于 dispatch、Agent `callUUID`、Session registry 和 FreeSWITCH `fastcall_call_id`。
- `origination_uuid` 用于关联早到事件，`freeswitch_uuid` 用于实际媒体和挂断；正常相同但分别保存校验。
- `adapter_boot_id` 区分 Adapter 启动实例并清理此前 boot 的未 ready Session；新 Call 的 `claim_generation` 固定为 1，历史值仅用于兼容旧记录和事件。`adapter_owner_epoch/adapter_owner_lease_until/originate_deadline_at` 是 **Cell 内**的授权与恢复栅栏：初始授权写 epoch=1，续租不改业务 `state_version`，存量初始化和过期自接管使用数据库时间。当前可部署多个独立 Cell；同一 Cell/incarnation 内支持新 Adapter 对过期 lease 的接管并递增 owner epoch，但不允许并发多 writer，也不开放跨 Cell/incarnation 接管；旧 Cell 的媒体和 Agent 不迁移。
- `bgapi` Job-UUID 只用于诊断，不作为业务或通道标识。
- `call_count` 按 `dial_requested_at IS NOT NULL` 的 Call 数派生；`last_call_id` 取最大 `call_no`，不重复持久化。该计数与 `answered_at/ended_at/duration_sec` 是系统内部呼叫事实，不是运营商计费次数、billable seconds 或账单金额；客户费用使用下方独立通信事实和 `call_charge` 费率快照计算，运营商 CDR 用于成本账对账，不能反向改写客户计费秒数。
- `communication_started_at/communication_ended_at` 是用于后续客户计费的独立通信时间投影，来自同一 `communication_channel_uuid` 和 `origination_uuid` 的经验证 FreeSWITCH 源事件。`communication_fact_status` 区分 `partial/ready/fact_pending/exception`，`communication_fact_version` 独立递增，投影不增加业务 `state_version`。投影在电话状态提交后的独立 UOW 中执行，late terminal duplicate 可补写事实但不重复推进状态；结束优先采用 hangup complete，未提供时使用 destroy。周期恢复按 Call ID 轮转扫描所有具有 processed 通道事件的终态/unknown Call，包括 ready 记录，避免漏掉迟到的高优先级事件和批次饥饿；缺源时间戳、跨通道、多腿或结束早于开始不得自动形成 ready 事实。

### 8.3 结果码与重试

| 结果 | 默认行为 |
|---|---|
| `NO_ANSWER`、`USER_BUSY`、`TEMPORARY_NETWORK_FAILURE` | 可按任务配置重试 |
| `CALL_REJECTED` | 不重试 |
| `INVALID_NUMBER/UNALLOCATED_NUMBER` | 不重试 |
| `USER_HANGUP` | ready 后成功 |
| `VOICEMAIL` | 成功，`answered_by_human=false` |
| `ORIGINATE_RESULT_UNKNOWN` | 进入 checking |
| `CONFIRMED_NOT_DIALED` | 失败，不自动重试 |
| `CALL_CHECK_TIMEOUT` | `unknown` |
| `AGENT_READY_TIMEOUT` | 终结旧 Call；可按任务配置用新 Call 重试 |
| `MEDIA_CONNECTION_TIMEOUT` | 终结旧 Call；可按任务配置用新 Call 重试 |
| `MEDIA_BACKPRESSURE_OVERFLOW` | 终结旧 Call；可按任务配置用新 Call 重试 |
| `AI_PROVIDER_FAILED` | 终结旧 Call；可按任务配置用新 Call 重试 |

`dial_requested_at` 是授权/计次边界；授权提交结果未知时必须重读，不得据此重复 originate。重试使用新 Call 和新 `call_no`，历史不覆盖。`max_retries` 不含首次呼叫，间隔数必须等于重试次数；仅当前结果属于 `retry_on` 且额度未用完时消耗额度。`retry_count` 是已消耗额度和最近安排的重试序号，不等于已完成重拨数。等待容量、健康预检、未授权系统退避、`unknown`、禁呼、空号和人工修订不占自动重试额度；已接听后的 Agent/媒体技术失败只有显式配置对应 `retry_on` 才占额度重试，且旧通道未确认停止前不得释放重试。

## 9. 数据模型、事件与安全契约

### 9.1 数据表职责

| 表 | 职责与关键约束 |
|---|---|
| `tenant` | core 共享的 Tenant 归属与状态；Organization、console_user 和 membership ORM 留在控制面 |
| `adapter_cell` | Cell 固定 dispatch 地址、人工启停、独立 lifecycle drain、容量、注册代际、当前 Adapter boot 和 FreeSWITCH incarnation |
| `sip_trunk`、`sip_trunk_secret`、`tenant_trunk_grant`、`sip_trunk_health` | 公司级线路（含接入参数与 config_revision）、加密密码、Tenant 保障额度、按 `(cell_id,trunk_id)` 隔离的健康/熔断/恢复探测与 apply 状态；健康行同时绑定 Cell 当前 incarnation/registration epoch，并分别外键引用 Cell 和 Trunk |
| `robot_app` | 稳定应用归属、启停、草稿，以及可选共享并发/CPM、pacing 和独立 quota_version；额度不进入发布版本 |
| `outbound_task` | 不可变归属、固定 Robot 版本、时区、窗口、`quota_mode=task/app`、历史 Task 容量/速率、状态/结果版本；app 模式旧额度字段为 NULL；回调字段已移除 |
| `task_contact` | 加密号码/变量、HMAC、重试、活动 Call、最终结果；同任务客户 ID、号码和导入序号唯一 |
| `outbound_call` | 每次呼叫的不可变归属与固定 Cell/FreeSWITCH incarnation/Trunk、父子 failover、授权、通道、Session、核查、原始 Q.850/SIP 事实和状态版本 |
| `call_event` | 来源稳定事件 ID、脱敏 payload/hash、处理租约；同来源 ID 唯一，同 ID 不同 hash 为冲突 |
| `call_blacklist` | 加密号码与 HMAC 版本、来源、有效期；首次/重试和最终栅栏均检查 |
| `webhook_endpoint`、`webhook_credential` | Tenant 回调地址（软删除）与加密签名密钥；端点模型在 core，密钥模型在控制面 |
| `webhook_delivery` | 事务性 Outbox、`endpoint_id` 维度幂等、地址/payload 快照、分析等待状态机与冻结 body、租约和重试状态 |
| `scheduler_state` | 单行全局 `next_dial_at`、动态并发/CPM、额度版本和更新时间；行锁串行化预留、授权和额度修改，不作为 Scheduler 所有权或 fencing |
| `outbound_call_analysis` | 独立业务分析（含 analysis_id/version/claim_generation 幂等字段），不改变电话技术结果或触发重试 |

号码使用 E.164 和带版本认证加密，去重/禁呼使用 keyed HMAC。新记录使用 active HMAC key 签名，查询可遍历所有接受中的版本。仓库目前只提供多版本签名与查询能力，不提供自动 HMAC 重建、无旧命中校验或旧 key 删除流程。

### 9.2 事件 ID 与 FreeSWITCH 事实

FreeSWITCH 事件 ID 组合实例/Core UUID、boot/stream epoch、通道 UUID、事件类型、`Event-Sequence` 和源 `Event-Date-Timestamp`；缺少序号时使用规范化事实 hash。事件 ID 和 payload hash 不含 Adapter boot 或本地接收时间；`occurred_at` 优先使用 FreeSWITCH `Event-Date-Timestamp`，本地时间只作为降级及 `received_at`。原始事件先写 `observed`，由当前 owner 应用并在同一事务标 `processed`，失败保留并重试，超过上限进入 `dead`；通用 EventWorker 不领取这些状态。事件重放只重建状态，不重新拨号。

主通道按实际 Channel UUID 和 `origination_uuid` 关联，再校验 `fastcall_call_id`；不得让其他通道覆盖主通道或创建第二个 Agent Session。

### 9.3 时间窗与重试时间

- 使用 IANA timezone，窗口为本地半开区间 `[start,end)`。
- `days` 使用 ISO 8601，跨午夜以开始日为准，重叠窗口取并集。
- DST 不存在或有歧义时该日窗口停用并告警；排除日期为本地日期。
- 窗口外重试顺延到下一窗口，不得超过任务截止时间。

### 9.4 结果修订通知

内部结果修订始终更新 `result_revision`。只有显式开启时才生成/投递 `contact.result_changed`；默认关闭不影响 API 查询和对账，但不能要求客户仅靠 Webhook 得到后续修订。

## 10. 历史 Mock 数据兼容

Mock Call 运行功能已移除。历史 `outbound_task.origin=mock_call` 和 `outbound_call.mock_browser_uuid` 字段继续保留，用于读取既有 Task、Call、Agent 和 Webhook 事实；不基于这些字段创建新任务或媒体通道。正式任务仍只使用 `origin=outbound`。
