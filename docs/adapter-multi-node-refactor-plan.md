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
| `lifecycle_drain_epoch` | `BIGINT NULL` | 生命周期 drain 的注册代际，与人工状态分离 |
| `lifecycle_drain_boot_id` | `VARCHAR(40) NULL` | 发起 drain 的 Adapter 进程 |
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

#### 数据与迁移契约

- `sip_trunk_health` 的主键升级为 `(cell_id,trunk_id)`，不新建第二份健康事实表。
- 每行增加 `freeswitch_instance_id` 和 `registration_epoch`，分别绑定当前 FreeSWITCH Core-UUID 和 Cell 注册代际。
- `adapter_cell` 保存 `previous_freeswitch_instance_id`，使旧 Call 收口中断后仍可识别 NULL legacy。
- 存量健康记录回填 `cell-default`，同时清空 applied/健康/观察时间/探针证据并置为 pending/unknown，不能沿用迁移前证据；升级 SQL 先使旧证据失效，再补建 disabled 的默认 Cell 占位并执行会隐式提交的 DDL，为 `cell_id/trunk_id` 分别保留外键；仅占位行在首次真实 Adapter 注册时激活，已有管理状态不被重启覆盖。新 Trunk 为所有已注册 Cell 创建 pending 状态，新 Cell 注册时也为所有既有 Trunk 补建 pending；配置变更将所有 Cell 标为 pending。
- 全局 Trunk/Grant 容量和 CPM 仍表达运营商及 Tenant 总额度；Cell 容量由本 Cell 的活动 Call 派生。

#### Adapter 写入与 fencing

- Cell 注册事务为全部既有 Trunk `insert-or-get` 状态，并将本 Cell 行重置为当前 incarnation/registration epoch、pending/unknown、空 observed/probe lease；旧 applied/healthy 不得复用。
- TrunkProvisioner 只扫描当前 Cell 的 pending/revision 不匹配记录。
- TrunkHealthService 只写当前 Cell 的探测记录；技术故障和恢复证据按 Call 的 Cell+incarnation 归属。
- Provisioner/HealthService 共用当前 Cell registration guard；在任何新文件写入、killgw/rescan/probe 和 DB 提交前都重新校验 Cell+Core-UUID+registration epoch，不能只保护最后的数据库回写。数据库不能撤回已经开始的外部命令；失租后不得发起新命令，条件回写拒绝旧结果，并按通道/线路核查清理已知副作用，不承诺原子撤销在途 ESL/文件操作。
- 新 Trunk 与新 Cell 的交叉状态补建共用 `scheduler_state` 行互斥，且 Provisioner 每轮对当前 Cell 执行 insert-or-get 修复缺失行，避免 READ COMMITTED 下双方互不可见造成永久漏行。
- apply/health 回写以完整元组做条件更新，并同时验证 `adapter_cell` 当前注册；旧 writer 不得覆盖新实例状态。
- `CellRegistrationError` 必须穿透所有周期任务包装并终止 Adapter，不能由 provisioning/health 的普通异常捕获吞掉。
- 共享 `lock_routed(call_id)` 是唯一路由聚合锁入口：先按既有顺序锁 Task/Contact，再锁 Call 所属 Cell，然后依次锁 Tenant、Trunk、Grant、CellTrunkHealth、Call；与 Scheduler 预留保持同一顺序。全部使用 `populate_existing + FOR UPDATE`，健康行禁止仅按 Trunk 查询。

#### Scheduler 联合选路

- 预留事务仍使用同一 UOW/Session，锁序为 scheduler_state → App → Task/Contact → Cell → Tenant → Trunk → Grant → CellTrunkHealth → Call。
- 候选读取所有 enabled 且心跳新鲜的 Cell，再读取其 Cell+Trunk 健康；禁止回退到全局健康行。
- 候选排序综合健康、Cell 使用率、Grant 使用率和最早未服务时间，并使用稳定 ID 决胜。
- 选中后使用 `populate_existing + FOR UPDATE` 复核 Cell 和所有路由状态，避免锁等待后的旧 identity-map。
- 内部 selector 返回锁定的 Cell 与 `trunk_id`，在同一预留事务写入 Call；非默认 Cell ID 必须满足稳定标识；dispatch URL 仅允许 HTTP(S)、合法 DNS/IP 主机和可选端口，不接受 userinfo、query、fragment、空白或控制字符。
- 父 Call failover 仍排除父 Trunk，不改变 route_attempt=2 的限制。

#### Console 与 API 兼容

- 不改变现有 Trunk API 字段。列表健康状态是各 Cell 的聚合投影，而不是任意一行。
- Repository 保留与现存 Cell 当前 incarnation/epoch 匹配的完整 `(cell_id,trunk_id)` 行集合，孤儿和旧 writer 行不参与投影。可用性字段采用任一 enabled、心跳与观测新鲜的当前 Cell；apply 收敛采用任一当前 Cell 未 applied 即为 pending/failed；revision 不得任意取一行。
- browse/count 使用健康 `EXISTS` 或先聚合后过滤，不按健康行重复 Trunk；total 始终按 Trunk 计数，游标仍按 Trunk code。
- Trunk 启用要求至少一个 Cell 满足当前 revision、健康新鲜和 apply 完成；无可用 Cell 时仍拒绝启用。
- 若同一请求同时修改 Gateway/password 并从任何非 enabled 状态（disabled 或 draining）转为 enabled，直接拒绝该组合，要求先在原状态完成新 revision 收敛；只有 revision 不变时才执行启用检查。

#### 验收

- SQLite：双 Cell 独立 applied/health/failover/recovery、配置变更全 Cell pending、Console 聚合、联合选路和锁内刷新。
- 独立 MySQL：增量 DDL、双 Session 注册/心跳、联合预留和容量竞争。
- 阶段二完成前不部署多 Cell；真实服务器继续保持单 Cell。

### 阶段 3：StatefulSet 与生命周期

#### 生命周期契约

- `adapter_cell.admin_status` 只表达人工意图；新增可空 `lifecycle_drain_epoch/lifecycle_drain_boot_id` 表达进程生命周期 drain。Scheduler、readiness 和 Adapter 授权对人工 `draining/disabled` 或 lifecycle drain 取并集排除。新 registration epoch 只清理旧 lifecycle drain，不改变人工状态。
- Adapter 提供内部 `POST /internal/v1/cell/drain` 和 `GET /internal/v1/cell/status`，使用现有 Adapter token；drain 以 Cell+boot+incarnation+registration epoch 条件写入上述 lifecycle 字段，失租旧进程不得改变新进程状态。
- Adapter 最终授权在 Gateway probe、状态推进和 originate 前拒绝不可接单 Cell，按既有预授权失败释放 reserved Call，不消耗业务 retry。在途事件、媒体和挂断继续处理。
- readiness 要求当前注册元组匹配且可接单；drain 返回 503，但 `/state/up` 保持存活。
- 新注册事务原子撤销同 Cell 其他 boot 的活动 Call lease；事件应用检查完整当前注册元组，直接/持久化挂断在外部命令前重新 fencing，媒体回调同理。失租后刚发出的命令无法由数据库撤回，仍走通道核查。
- Call 已有非空 `cell_id` 但 Cell 行或 URL 不可用时应返回 `CALL_CELL_DISPATCH_UNRESOLVED`，禁止回退全局 Service；只有 NULL legacy Call 可使用 default Cell 兼容路径。
- lifecycle 锁覆盖授权到 originate 的完整区间；跨进程失租仍以 originate 后复查和已知通道清理收口。`CHANNEL_ANSWER` 先提交事实但保持 observed，录音/媒体任务的 Agent Session claim 持久化成功后才标 processed；回调失败可由当前 owner 重试。
- preStop 先 drain，再轮询本 Cell 活动 Call；正常 SIGTERM 也执行 drain 和等待。等待期间事件泵、心跳、媒体、核查和 Trunk 周期任务继续，达到 `FASTCALL_CELL_DRAIN_TIMEOUT_SECONDS=240` 后退出并由 K8s 完成终止，不把结果未知写成已挂断。owner/incarnation 失租等致命错误不等待旧通话。

#### StatefulSet 与网络

- 使用 StatefulSet 稳定名称 `fastcall-cell-N`、headless Service 和 Pod DNS 作为 dispatch 地址；保留稳定的 `fastcall-adapter` ClusterIP Service 仅用于允许负载均衡的 analysis 等请求，不用它随机路由 Call 控制或媒体。
- 每 Pod 一个 FreeSWITCH+Adapter。普通 volume-init 先初始化目录权限；FreeSWITCH 使用 `initContainers + restartPolicy=Always` 原生 sidecar（要求支持该能力的 K8s 版本），startupProbe 通过 ESL 验证 `mod_sofia/mod_audio_stream` 后才启动 Adapter，并保证后于 Adapter 终止；ESL 和媒体地址均为 Pod loopback。
- 同一个每 Pod Gateway `emptyDir` 分别挂载到 Adapter `/run/fastcall-gateways` 与 FreeSWITCH `/etc/freeswitch/sip_profiles/external`，volume-init 设置 FreeSWITCH 可读权限。WSS 三文件来自只读 TLS Secret；录音/日志和 FreeSWITCH DB 使用每 Pod PVC。新 incarnation 从 DB 重放 Gateway，不能信任旧文件作为健康证据。
- 默认 `OrderedReady`、滚动更新和 preStop drain，`terminationGracePeriodSeconds=300`；不使用 HPA 或自动缩容。扩容前必须存在可用 Trunk/Grant；缩容按最高序号逐个 drain。
- 除 headless Service 外，渲染器为每个 ordinal 生成独立 LoadBalancer Service，按 `statefulset.kubernetes.io/pod-name` 固定选择 Pod。每个 Cell 使用确定的 SIP/WSS/RTP 端口，Service 外部端口与容器端口 1:1，禁止会改变 SDP 端口语义的非对称 NAT。可分配不同外部 IP，也可在同一 IP 上使用互不重叠的端口范围。
- FreeSWITCH entrypoint 根据稳定 ordinal 选择 `FREESWITCH_EXTERNAL_IPS` 中对应地址并计算端口；Compose 默认 ordinal 0 保持原端口。验收必须检查实际 SDP 地址/端口及双向 RTP。

#### 验收

- 单元/API：drain 幂等与 fencing、reserved 零副作用拒绝、readiness、draining 重启恢复、正常退出等待与超时。
- 清单渲染：双 Pod 稳定身份、原生 sidecar、loopback、卷、探针、preStop 和更新策略；YAML 可被解析且不含 Secret 明文。
- 本地或测试集群验证扩容、Cell 替换、缩容和滚动升级；替换后验证旧 incarnation 的 Call 不被新 FreeSWITCH 接管或误用通道证据，不直接杀有通话的 Cell。真实双 Cell PSTN 故障矩阵仍属阶段 4。

### 阶段 4：双 Cell 真实验收

- 多 Task 并发分配，同一 Call 的 originate、事件、媒体、Agent 和录音均在固定 Cell。
- Cell A 在授权前、originate 中、ringing、answered、talking 故障，Cell B 只承接新 Call。
- 不重复 originate、不误释放 Contact、不产生跨 Cell 媒体或双 Agent。
- 多 Trunk failover、Transcript、分析、Webhook、录音和运营商计次一致。
- 分别验证扩容、drain、缩容和滚动发布时间。

已完成真实并发分流子项（2026-12-11，UTC）：两个正式 Open API Task 同时创建并重叠通话，Scheduler 分别选择 `fastcall-cell-0/1`；两路均完成 originate、ANSWER、Agent ready、双向 RTP、非静音录音、正常终态、Contact 释放和 Agent Transcript/分析落库，关键事件各一条且均为 processed，通道均已清理。结果为 `PRELIMINARY_PASS`，因为尚无人工双向听音确认。验收中修复了 Agent 正常挂断后误发 `session.failed`，以及 FreeSWITCH 媒体结束早于终端事件时 Adapter 误报 `AI_PROVIDER_FAILED` 的竞态。测试线路使用项目支持的免注册 + Digest 模式；当时观察到同一 12voip 账号双 Cell 出现 904 抖动；后续抓包已定位为多 A 节点间 Digest 鉴权未保持粘滞，不能归因于双 REGISTER 本身。多 Trunk failover、Webhook 实收和运营商计次对账仍未完成。

后续真实验收（2026-12-12，UTC）：

- 在途 drain 让新 Call 只进入另一 Cell，旧 Call 双向 RTP 继续并自然结束；两阶段在途滚动各约 36.4 秒；在途缩容 25.92 秒、恢复扩容 12.93 秒。drain 超时测试保留旧 Call/Contact 活动事实，替换后以 `FREESWITCH_RESTARTED` 收口，未伪造旧 DESTROY，录音随 PVC 保留。
- 授权前崩溃释放未授权预留并由新 Call 接续；授权后未 originate 保持 `checking/ORIGINATE_RESULT_UNKNOWN`，没有补发或误释放；originate 已发出但结果未落库时由预接听看门狗以 `NO_ANSWER` 清理，未重复 originate。ringing、answered、talking 崩溃均验证单 Agent、Contact 和通道清理。FreeSWITCH 替换复用超时缩容的 incarnation 证据，旧 Call 不被误恢复。
- 修复 `CHANNEL_PROGRESS_MEDIA` 未订阅导致 ringing 缺失、旧 boot 已 ready 孤儿 Session 遗留 talking，以及 Agent 初始音频突发导致的 500ms 队列立即失败。背压采用有界 500ms 队列加自然 WebSocket/TCP 背压，连续 5 秒无输出进展才失败；未扩大队列或改变采样率。
- 12voip 的 904 已抓包证明是同一通 Call 的首次请求与 Digest 鉴权重试跨多个 A 记录节点，第二节点再次返回 401 后由 Sofia 本地生成为 904；不是欠费、密码错误，也没有证据表明与 SRV 有关。测试 Pod 曾临时固定节点并启用 `disable-srv`，没有修改正式默认配置。后续通过 Trunk 可选 `outbound_proxy/auth_realm/from_domain` 支持固定信令下一跳且保持身份域，不将固定 IP 作为所有供应商的默认配置。运营商偶发失败与代码故障分别记录，不宣称多供应商兼容验收已经完成。
- 多 Trunk failover、Webhook 实收、运营商计次对账、人工双向听音和长时间容量/音频延迟验收仍未完成，结论保持 `PRELIMINARY_PASS`。

## 10. 兼容与回滚

- 数据库只扩展，第一阶段不删除旧字段或旧状态表。
- 新二进制先兼容 NULL/default Cell；旧二进制是否可运行必须在升级文档中明确，不假设自动向前兼容。
- 多 Cell 缩回前必须 drain；不能通过直接删除 Pod 回滚。
- 回滚代码前必须排空/接管 `observed` 事件和在途 owner 操作。
- Git 回退不撤销外部副作用；数据库已升级时采用向前修正，不假装数据库随 Git 回滚。

## 11. 当前状态

- [x] 阶段 0：既有正确性修复和单副本 owner 基础。
- [x] 阶段 1：默认 Cell 数据、Cell 作用域和单 Cell 兼容（实现、单元测试、7 项相关 MySQL 实库测试、真实 Open API/Adapter/Agent 外呼和 Codex 评审完成）。
- [x] 阶段 2：Cell 级 Trunk 状态和多 Cell 选路（实现、549 项单元测试、27 项 MySQL 实库测试和 Codex 最终评审通过；VPS 单 Cell 迁移、真实 Open API/Adapter/Agent 外呼与无在途通话重启恢复通过；`f8ce837` 修复验收工具的真实通道字段与媒体统计解析后，基线和 Agent 全链路技术门禁均为通过；未部署多 Cell，300 秒基线和人工双向音频确认未执行）。
- [x] 阶段 3：StatefulSet 生命周期（实现、575 项单元测试、MySQL 回归和 Codex 评审完成；VPS Compose 单 Cell 与 K3s `v1.37.3+k3s1` 真实部署通过，覆盖扩容、preStop drain、缩容、恢复扩容、双 Cell 滚动发布及 K8s 真实 PSTN 全链路；最终 300 秒真实基线（301.46 秒非静音录音、双向 RTP 各 15029 包）和正式 Agent Task 通过；人工双向听音仍未确认。验收后停止 K3s 工作负载并恢复 Compose 服务）。
- [ ] 阶段 4：双 Cell MySQL/K8s/PSTN 验收（并发分流、在途发布和分阶段崩溃矩阵已完成；多 Trunk failover、Webhook 实收、运营商计次对账、人工听音及长期容量/音频延迟验收未完成）。
