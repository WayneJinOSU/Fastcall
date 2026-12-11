# Fastcall Cell 多 FreeSWITCH 技术设计

> 状态：设计评审后分阶段实施。本文是改造计划与验收契约，不代表当前已经支持多 Cell。
> 当前实现事实以 `docs/modules/` 为准。每阶段完成后同步模块文档和本文状态，未执行的数据库、K8s、FreeSWITCH 或 PSTN 验证不得写成通过。

## 1. 背景与决策

当前 Adapter 的拨号上下文、Agent Session、媒体 registry 和 ESL 事件处理均与单进程绑定。`badcf16` 已加入 Call owner、owner lease、稳定 FreeSWITCH 事件身份和 `observed` 事件泵，但其原计划是多个 Adapter worker 共享一个 FreeSWITCH。

本次调整为 **Cell 分区**：每个 Cell 包含一个 FreeSWITCH 和一个 Adapter，二者在 K8s 中共处一个 Pod。Call 在拨号前固定 Cell 和 Trunk，通话期间不改变 Cell。

选择该方案的原因：

- 保留现有 Adapter 的媒体 registry、Agent 连接和 ESL 单消费者模型；
- 每个 FreeSWITCH 的事件、媒体和 Gateway 配置只有本 Cell 的 Adapter 处理；
- 水平扩展由控制面的 Cell 选路完成，不需要 Redis Leader、消息队列或媒体迁移；
- Cell 故障只影响本 Cell 的在途 Call，新 Call 可分配给其他健康 Cell。

已提交的事件/媒体正确性修复必须保留。owner epoch/lease 重新定位为 **Cell 内新旧 Adapter Pod 的 fencing**，不是多个 worker 共享同一 FreeSWITCH 的依据。

## 2. 目标与非目标

### 目标

- 多 Task 的 Contact 可按容量分配到不同 Cell；同一 Task 不绑定 Cell。
- 每个 Call 持久化 `cell_id` 和 `trunk_id`，同一次呼叫始终固定。
- Cell 注册、健康、容量、drain 和 dispatch 路由有明确契约。
- Trunk 的配置应用和健康观测能够区分不同 Cell。
- Cell 替换时，旧 Adapter epoch 不得继续执行状态写入或外部命令。
- 保留现有多 Trunk 选路、一次 route failover、业务重试、Webhook Outbox 和公共 API。

### 非目标

- 在途媒体跨 Pod/Cell 迁移；
- FreeSWITCH 热备或旧 Agent Session 恢复；
- Redis Leader、Kafka、通用 Service Mesh 或自研 Operator；
- 第一阶段开放多 Cell、HPA 或自动缩容；
- 为 Cell 拆分 Fastcall 与 Agent 数据库；
- 改变客户 Open API、Console 任务接口或 Webhook payload。

## 3. 核心不变量

1. 同一 Call 最多一次 originate；接管、恢复、核查和 review 均无补发权限。
2. 一个 Call 在其整个生命周期内只属于一个 Cell；重试和 failover 必须创建新 Call。
3. 一个 Cell 同时只有一个有效 Adapter owner epoch；旧 epoch 不得写 Call、应用事件、挂断或操作媒体。
4. 一个 FreeSWITCH 只有一个 Adapter 事件消费者和一个 Gateway 配置写者。
5. Contact 只有在可靠通道终态后才能释放重试/failover；`CHANNEL_HANGUP_COMPLETE` 只记录事实。
6. Cell 失联不代表通道已经停止，不能把“未观察到”写成 `CONFIRMED_NOT_DIALED`。
7. owner lost 本期不自动 route failover、不自动产生第二个 Call。
8. 未授权预留仍由 Scheduler 过期释放，不消耗业务重试。
9. 数据库回滚不能撤销 originate、运营商计次、录音或已发送 Webhook。

## 4. 目标架构与调用关系

```text
Open API / Console
        │
        ▼
Scheduler ──扫描所有 running Task──> 为 Contact 选择 Cell + Trunk
        │                              创建 reserved Call
        ▼
CellDispatcher ──按 cell_id 固定上游──> 对应 Adapter
                                          │ Pod 内 ESL
                                          ▼
                                      本 Cell FreeSWITCH
                                          │ 本 Call 固定 Gateway
                                          ▼
                                       运营商

FreeSWITCH ──ESL──> 本 Cell Adapter
FreeSWITCH ──媒体──> 本 Cell Adapter ──Agent WS──> 共享 Agent 集群
Adapter ──共享 Core/UOW──> Fastcall MySQL ──Outbox──> Webhook Worker
```

- Task 不绑定 Cell；一个 Cell 可承载多个 Task。
- Agent 不需要按 Cell 部署；Agent Session 由 Call 所属 Adapter 建立。
- Cell 故障后旧 Call 不迁移；新 Call 使用其他健康 Cell。
- 授权前失败的新 Call 可重新选择 Cell + Trunk。
- 技术 failover 子 Call 必须换 Trunk，可选择另一个健康 Cell。
- `unknown` 不自动换 Trunk 或 Cell。

## 5. 数据契约

### 5.1 `adapter_cell`

第一阶段新增：

| 字段 | 类型 | 语义 |
|---|---|---|
| `id` | `VARCHAR(64)` PK | 稳定 Cell ID，如 `cell-default`、`fastcall-cell-0` |
| `dispatch_url` | `VARCHAR(255)` | Scheduler 使用的固定 Adapter 内部地址 |
| `admin_status` | `VARCHAR(16)` | `enabled/draining/disabled` |
| `max_concurrent_calls` | `INT` | 经压验的 Cell 容量，不是 K8s CPU 指标 |
| `adapter_boot_id` | `VARCHAR(40) NULL` | 当前注册进程 |
| `registration_epoch` | `BIGINT NOT NULL DEFAULT 0` | Cell 注册代际，心跳和状态回写的 fencing |
| `freeswitch_instance_id` | `VARCHAR(64) NULL` | 当前 FreeSWITCH Core-UUID/incarnation |
| `previous_freeswitch_instance_id` | `VARCHAR(64) NULL` | 注册变化前的 incarnation；收口完成后的重启仍能识别 NULL legacy |
| `last_heartbeat_at` | `DATETIME(6) NULL` | Adapter 周期心跳 |
| `created_at/updated_at` | `DATETIME(6)` | 审计和注册时间 |

不持久化实时 `active_calls`，统一由活动 Call 聚合派生。`draining/disabled` 不接新 Call，不影响在途 Call 的事件和清理。

### 5.2 `outbound_call.cell_id` 与 FreeSWITCH incarnation

第一阶段增加 `cell_id` 和 `freeswitch_instance_id`，均允许 NULL 以兼容旧库升级窗口：

- 新 Call 在预留事务中同时写入当前 Cell 和该 Cell 当前 FreeSWITCH incarnation；默认单 Cell 使用 `cell-default`；
- 增加 `(cell_id, status, id)` 索引，支持容量和恢复扫描；
- 终态后保留归属，不随 owner 接管改变；
- 第一阶段暂不向公共 Call DTO 暴露，避免无意扩大外部契约；
- 存量 NULL 只允许在一次性单 Cell 升级窗口归一化为默认 Cell/当前 incarnation，前提是运维确认仍是同一 FreeSWITCH；后续新 Call 不得再写 NULL。

Cell 重建产生新的 Core-UUID 后，旧 Call 的 incarnation 不匹配，不能使用新 FreeSWITCH 的通道证据、启动媒体或恢复 Agent。注册新 incarnation 后，以不带 Cell 行锁的独立事务将旧 incarnation 的已授权活动 Call 按 `failed/FREESWITCH_RESTARTED` 收口，不自动重试或 failover，并吸收其遗留 `observed` 事件；失败或崩溃时下次启动重试，未授权 reserved 仍由 Scheduler 正常过期释放。注册事务与收口事务分开，避免 Cell→Task/Contact 与 Scheduler 的 Task/Contact→Cell 锁序反转。新 Call 绑定新 incarnation。

### 5.3 Cell 级 Trunk 状态

目标阶段将 `sip_trunk_health` 的事实键从单独 `trunk_id` 扩展为 `(cell_id, trunk_id)`，包含：

- `apply_state/applied_config_revision/apply_error`；
- `health_state/registration_state/observed_at`；
- `health_observed_config_revision`；
- 技术故障计数、恢复探针和 probe lease。

Trunk 的目的地覆盖、全局并发、全局 CPM 和 Tenant grant 仍由现有 `sip_trunk/tenant_trunk_grant` 表达。不同 Cell 的注册和配置状态不得互相覆盖。

第一阶段继续使用现有单 Cell 健康表，第二阶段完成扩展、回填和 Console 聚合后，才允许注册多个 enabled Cell。不得用另一个 Cell 的 `applied` 证明本 Cell 已配置。

### 5.4 Cell 内 owner

沿用：

- `adapter_boot_id`：当前 Adapter 进程；
- `adapter_owner_epoch`：Cell 内单调递增的 fencing epoch；
- `adapter_owner_lease_until`：当前进程租约；
- `originate_deadline_at`：originate 结果未知的核查边界。

所有 adopt、takeover、renew、恢复扫描和 owner 事件泵必须以 `cell_id + freeswitch_instance_id + adapter_boot_id` 为作用域。新 Pod 只接管本 Cell、本 FreeSWITCH incarnation 的过期 Call，不扫描其他 Cell，也不接管旧 incarnation 的 Call。Cell 注册和心跳使用 `registration_epoch` 防止旧写者回写。

## 6. 选路与事务

目标预留事务保持同一 UOW/Session，顺序为：

```text
scheduler_state
→ App
→ Task
→ Contact
→ Cell
→ Tenant
→ Trunk
→ Grant
→ CellTrunkHealth
→ Call
```

不在网络调用期间持有数据库事务。全局 `scheduler_state`、App/Task/Trunk/Grant 锁序不得因 Cell 选路形成反向锁。

候选必须同时满足：

- Cell `enabled`、心跳新鲜、活动 Call 数小于 Cell 容量；
- Trunk/Grant 的目的地、启停、全局容量和速率合格；
- 本 Cell 的 Trunk 配置双 revision 匹配且健康新鲜；
- recovering Cell+Trunk 最多占用一个探针。

排序优先健康、Cell/Trunk 当前负载和最早未服务时间，保持稳定 tie-break。选定后锁行复核并写入 `cell_id/trunk_id`。failover 继续排除父 Trunk，不递归第二跳。

Adapter 最终授权复核 Call 的 Cell/incarnation 与本进程一致，并检查本 Cell 的 Trunk 状态。校验发生在状态推进、Gateway 探测和任何释放逻辑之前；错误请求返回稳定 `409 CALL_CELL_MISMATCH`，不授权、不 checking、不 originate、不释放 Contact。dispatch、即时 hangup、review restore/force-release 都经 CellDispatcher 路由；持久化 hangup 队列也只由对应 Cell 领取。analysis 不受 owner-control 限制。

## 7. 事件、媒体与恢复

- FreeSWITCH 事件身份使用 Core-UUID/实例 ID、Channel UUID、事件类型、Event-Sequence 和 Event-Date-Timestamp；不依赖 Adapter boot。
- 所有原始事件继续先写 `observed`，只有 Call 的 Cell/incarnation 与当前进程匹配且 owner 有效时才应用，并在同一事务标 `processed`。
- 媒体和 Agent 始终由 Call 所属 Cell 的当前 owner 处理。
- Cell 内媒体和 ESL 使用 Pod 地址，不经过全局 Adapter Service 随机负载均衡。
- `analysis` 仍走稳定 Service，按现有幂等键保存，不属于 owner-control。
- `draining` 只停止新 Call；在途事件、挂断、分析和 Webhook 必须继续。
- Cell 消失且通道结果未知时保持活动关系，等待证据或 review，不自动重拨。

## 8. 配置与部署契约

新增配置：

| 配置 | 默认值 | 用途 |
|---|---|---|
| `FASTCALL_CELL_ID` | `cell-default` | 稳定 Cell 标识 |
| `FASTCALL_CELL_DISPATCH_URL` | 现有 Adapter 地址 | Cell 注册和 Scheduler 路由 |
| `FASTCALL_CELL_MAX_CONCURRENT` | Adapter 全局容量的单 Cell 默认值 | Cell 新 Call 容量 |
| `FASTCALL_CELL_HEARTBEAT_SECONDS` | `5` | 注册和心跳周期 |
| `FASTCALL_CELL_STALE_SECONDS` | `30` | Scheduler 健康新鲜度 |

Compose 保留单 Cell，默认配置不改变现有调用方。阶段 1 强制 `FASTCALL_CELL_ID=cell-default`，其他值拒绝启动；Scheduler 只路由默认 Cell，即使数据库被人为加入第二个 enabled Cell 也不会使用。K8s 阶段使用 StatefulSet 稳定名称和每 Pod 配置卷；同 Pod 运行 FreeSWITCH 与 Adapter。

扩容流程：Pod 启动 → 本 Cell Gateway 下发/健康就绪 → 注册/心跳 → Scheduler 接新 Call。

drain 流程：标记 draining → 停止新 Call → 在途自然结束或按明确策略停止 → 清理完成后缩容。HPA 和自动缩容不在初期启用。

## 9. 分阶段实施与验收

### 阶段 0：保留已验证修正

- 保留 `badcf16` 中事件终态、原始事实、技术计数、非法 Agent 代际和事件幂等修复。
- 保留单副本 owner 基础，但不继续共享 FreeSWITCH 多 worker 路线。

### 阶段 1：默认 Cell 数据与单 Cell 兼容（本轮编码）

- 新增 `adapter_cell`、`outbound_call.cell_id/freeswitch_instance_id`、Cell registration epoch 和升级 SQL。
- Adapter 读取本 Cell FreeSWITCH Core-UUID，注册/更新 `cell-default` 及 incarnation；incarnation 改变时以独立事务收口旧活动 Call 并吸收遗留事件。Scheduler 通过 CellDispatcher 路由默认 Cell。
- 新预留写入默认 Cell 和当前 incarnation；存量 NULL 仅在声明的一次性升级兼容路径归一化。
- owner adopt/takeover/renew 和 Adapter 周期清理增加 Cell+incarnation 作用域。
- dispatch、hangup、review 和持久化挂断队列都经过 Cell 路由/过滤；错误 Cell/incarnation 在 ESL 或状态写入前返回 409。
- 保持现有单 Cell 健康模型和全部公共接口；非默认 Cell 拒绝启动，额外 enabled Cell 不参与路由。

验收：SQLite 行为测试、独立 MySQL schema/事务测试、全量单元回归；覆盖 reserved/dialing 错误 Cell 零副作用、事件自身 incarnation 错配不应用、NULL 默认归一化、额外 enabled Cell 不被使用、锁内 Cell 强制刷新、incarnation 改变时旧 Call/事件收口、originate 前后注册 fencing，以及新旧 Call 均只 originate 一次。第一阶段仍只运行一个 enabled Cell。

### 阶段 2：Cell 级 Trunk 状态与多 Cell 选路

- 扩展 `(cell_id,trunk_id)` 状态、回填、Console 聚合和 Adapter 本地写回；状态记录并校验 FreeSWITCH incarnation，apply/health 回写同时受 Cell registration epoch fencing。
- Scheduler 完成 Cell+Trunk 联合候选、锁内复核和容量派生。
- 双 Cell 测试不同注册、配置 revision、熔断和恢复探针。

验收前不得同时启用多个 Cell。

### 阶段 3：StatefulSet 与生命周期

- 提供 Cell StatefulSet、稳定身份、每 Pod 配置卷和 SIP/RTP 网络契约。
- 实现 readiness、心跳、drain 和有序发布。
- 验证扩容、Cell 替换、缩容和滚动升级；替换后验证旧 incarnation 的 Call 不被新 FreeSWITCH 接管或误用通道证据，不直接杀有通话的 Cell。

### 阶段 4：双 Cell 真实验收

- 多 Task 并发分配，同一 Call 的 originate、事件、媒体、Agent 和录音均在固定 Cell。
- Cell A 在授权前、originate 中、ringing、answered、talking 故障，Cell B 只承接新 Call。
- 不重复 originate、不误释放 Contact、不产生跨 Cell 媒体或双 Agent。
- 多 Trunk failover、Transcript、分析、Webhook、录音和运营商计次一致。
- 分别验证扩容、drain、缩容和滚动发布时间。

## 10. 兼容与回滚

- 数据库只扩展，第一阶段不删除旧字段或旧状态表。
- 新二进制先兼容 NULL/default Cell；旧二进制是否可运行必须在升级文档中明确，不假设自动向前兼容。
- 多 Cell 缩回前必须 drain；不能通过直接删除 Pod 回滚。
- 回滚代码前必须排空/接管 `observed` 事件和在途 owner 操作。
- Git 回退不撤销外部副作用；数据库已升级时采用向前修正，不假装数据库随 Git 回滚。

## 11. 当前状态

- [x] 阶段 0：既有正确性修复和单副本 owner 基础。
- [x] 阶段 1：默认 Cell 数据、Cell 作用域和单 Cell 兼容（实现、单元测试和 Codex diff 评审完成；独立 MySQL/PSTN 验收待执行）。
- [ ] 阶段 2：Cell 级 Trunk 状态和多 Cell 选路。
- [ ] 阶段 3：StatefulSet 生命周期。
- [ ] 阶段 4：双 Cell MySQL/K8s/PSTN 验收。
