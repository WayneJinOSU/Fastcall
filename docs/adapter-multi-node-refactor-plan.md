# Adapter 多节点改造技术设计（实施计划）

> 状态：实施中。本文是改造计划与验收契约，不代表当前已经支持多副本。
> 当前实现事实仍以 `docs/modules/` 为准；每阶段完成后再同步正式模块文档，并更新本文状态。
> 评审：已经过两轮 Codex 方案评审；本文将评审要求的闭环条件落实到字段、状态、事务和验收。

## 1. 背景与目标

当前 Adapter 的拨号上下文、Agent Session、媒体 registry 和 ESL 事件处理均与单进程绑定，`adapter_boot_id != current_boot` 还被用于识别遗留 Session。直接将 Deployment 改为多副本会产生非所有者清理、媒体误路由、重复事件应用和 Gateway 多写。

目标是在保持单 FreeSWITCH、共享 MySQL、现有多 Trunk 选路和公共业务接口的前提下，支持多个 Adapter worker：

- 新 Call 可由任一健康 worker 接收，数据库授权胜者成为唯一 owner。
- 每个 Call 的 Agent、媒体、电话事件应用和恢复只由当前 owner 执行。
- owner 失联后由其他 worker 接管核查和停止，不迁移媒体、不补发 originate。
- Trunk 配置与周期健康探测继续由专属单写者负责。

非目标：Redis Leader、FreeSWITCH 热备、媒体跨 Pod 迁移、旧 Agent Session 恢复、多 FreeSWITCH 分区。

## 2. 不可变量

1. 同一 Call 最多一次 originate；接管、恢复、review 和事件重放均无补发权限。
2. 只有完成授权、持有本地发送上下文并仍持有同一 owner epoch 的进程可 originate。
3. 非 owner 不得改变 Call/Contact、启动媒体、执行 Agent hangup 或应用电话事件。
4. 需要停止并允许重试/failover 的 Contact 只能在 CHANNEL_DESTROY 或完整核查后的可靠停止证据下释放；ESL 不可达不等于通道停止。现有 `session.completed` 的业务成功终态不重试，保持原语义，不在本改造中改变。
5. 多 Trunk 一次 route failover、普通业务重试、Webhook Outbox 和 UOW/DAO 锁顺序不变。
6. owner lost 本期不自动 route failover、不自动产生第二个 Call。
7. 所有 worker 连接同一个 FreeSWITCH 和同一 Core-UUID 事件流；多 FreeSWITCH 需另设 `freeswitch_instance_id`，不在本期实现。

## 3. 总体运行边界

```text
Scheduler ──新 reserved Call──> Adapter Service ──> 任一 worker
                                      │
                                      └─ DB 授权胜者 = Call owner

FreeSWITCH ──事件──> 所有 worker 写 observed 事实
                         │
                         └─ 当前 owner + epoch 应用并标 processed

owner Adapter Pod <──现有 WebSocket 控制事件/媒体──> 独立 Agent Service
Agent ──analysis──> 稳定 Adapter Service（owner 无关、幂等）

controller（单副本）──> Gateway XML / killgw / rescan / 周期 health probe
```

worker 与 controller 使用同一镜像和包，但使用不同组合入口。worker 不运行 provisioning 或周期 health probe。每通电话的技术故障和恢复证据仍由 Call owner 写入，不搬到 controller。

## 4. 数据契约

### 4.1 `outbound_call` 扩展

| 字段 | 类型 | 语义 |
|---|---|---|
| `adapter_owner_epoch` | `BIGINT NOT NULL DEFAULT 0` | 初始授权、接管、终态 review 时递增；拒绝同一进程的旧在途命令 |
| `adapter_owner_lease_until` | `DATETIME(6) NULL` | 当前 owner 租约；NULL 表示从未持有或尚未迁移的遗留记录 |
| `originate_deadline_at` | `DATETIME(6) NULL` | 授权时持久化的 originate 结果未知核查边界 |

不增加重复的 `owner_state` 或 `media_owner_epoch`。现有 `status/dial_phase/session_state/termination_reason` 继续表达业务状态。

索引至少覆盖：

- owner 续租：`(adapter_boot_id, adapter_owner_epoch, adapter_owner_lease_until)`。
- 过期扫描：`(adapter_owner_lease_until, status, id)`。

### 4.2 时间、续租与接管

所有 owner 比较和 deadline 使用 MySQL `UTC_TIMESTAMP(6)`，不比较 Pod 应用时钟。

owner 写入统一携带：

```sql
WHERE id = :call_id
  AND adapter_boot_id = :boot_id
  AND adapter_owner_epoch = :expected_epoch
  AND adapter_owner_lease_until > UTC_TIMESTAMP(6)
```

初始授权将 epoch 从 0 变为 1，并写入 lease 和 originate deadline。续租只更新 lease，不增加业务 `state_version`，且要求旧 lease 尚未过期。

接管只能在 `lease_until IS NULL OR lease_until <= UTC_TIMESTAMP(6)` 时通过一次条件更新完成：

```text
epoch + 1 → 新 boot → 新 lease → ADAPTER_OWNER_LOST 停止意图
```

初始建议 5 秒续租、30 秒租约；正式值根据 MySQL P99、event-loop 暂停和断网故障注入调整。首次续租失败只停止新 dispatch；lease 到期后本地 watchdog 停止媒体/Agent，其他 worker 才可接管。

升级兼容必须在 `observed` 入口启用前完成：先按旧规则清理 `owner_epoch=0` 的遗留未确认/未 ready Call，再为其余活动 Call 原子初始化 owner、epoch=1 和新 lease。阶段 1 的单副本过期 lease 自接管只恢复事件消费，不提前启用多节点 owner-lost 终态策略；多节点接管和 owner-lost 停止仍在后续阶段启用。

### 4.3 `call_event` 状态

原始 FreeSWITCH 事件先写 `observed`，不能写 `pending`，因为现有通用 EventWorker 会领取 `pending/retrying`。

```text
observed --当前 owner 应用成功--> processed
   └────应用失败，保留 observed + last_error/next_process_at
```

事件、Call 状态推进和 `processed` 必须同一事务提交。`process_owner/process_attempts` 可记录应用诊断，不另建事件表。

每个事件最多应用 10 次，退避后仍失败则标记 `dead` 并告警，进入人工恢复。同一 Call 的后续事件可按确定顺序继续，终态状态机必须吸收迟到的非终态事件；`CHANNEL_DESTROY` 自身为 `dead` 时不得释放 Contact，必须保持活动关系并告警。跳过 `dead` 非终态事件不得让旧 PROGRESS 覆盖后续的 ANSWERED/TALKING。

## 5. 拨号契约

新 reserved Call 可派给任一 worker。有效 lease 的非 owner 返回 `409 CALL_OWNED_ELSEWHERE`，不 checking、不 originate、不释放 reservation。lease 过期时返回 `recovery_pending`，后台接管，仍禁止 originate。

同一 owner 且本地发送上下文已 STARTED 时保留 `already_started`。owner 相同但本地无发送上下文时沿用核查语义，不因进程内锁缺失而获得补发权限。

授权事务写入 owner、epoch、lease、`ORIGINATING` 和 `originate_deadline_at`。ESL 调用前再次以 boot+epoch+lease 校验。originate deadline 必须覆盖 ESL 总超时和核查宽限；接管者遇到 dialing/unknown 只等待与核查，不能因一次 `uuid_exists=false` 判定未拨号。

`originate_deadline_at` 只决定何时允许接受“同实例、连续多次无通道”的停止证据，不直接触发状态变化。`check_deadline_at` 继续是现有 900 秒检查上限，只能由当前 owner 执行 `expire_checks` 并转为 unknown；非 owner 的全局扫描不得推进它。若 originate deadline 已过但仍无可靠证据，保持 checking 直至 check deadline 或人工 review。

## 6. FreeSWITCH 事件契约

### 6.1 身份与持久化

事件 ID 使用 FreeSWITCH 稳定坐标：Core-UUID/实例 ID、Channel UUID、Event-Name、Event-Sequence、Event-Date-Timestamp。缺序号时使用稳定事实 hash，不包含 Adapter boot、owner epoch 或本地接收时间。同 ID 不同 hash 为冲突告警，不得覆盖事实。

所有 worker 可插入 `observed`。非 owner 遇到重复 `observed` 只保留；owner 遇到其他 worker 已写入但尚未 `processed` 的重复事件，仍必须应用。

### 6.2 owner 事件泵

owner 在启动、取得 epoch 和不超过 1 秒的周期中，主动查询并应用其 Call 的 `observed` 事件。不能只依赖接管时重放，否则 owner 漏接事件但仍正常续租时，事件会永久停留。

应用顺序为源事件时间、Event-Sequence、稳定 event ID；缺时间或序号时使用确定性 ID 兜底。状态必须单调：迟到 PROGRESS 不得回退 ANSWERED/TALKING，终态保持吸收性。

接管后重放该 Call 全部未处理事件。HANGUP_COMPLETE 仍只保存事实；DESTROY 才终态化、释放 Contact 和更新每 Call 技术证据。

## 7. Agent 与媒体契约

Agent 是独立远端服务，不运行在 owner Pod。owner Adapter Pod 持有该 Call 的 Agent WebSocket、媒体 registry 和会话状态。Kubernetes 通过 Downward API 注入 `POD_IP`，FreeSWITCH 媒体地址为 `ws://$(POD_IP):8767/internal/media/{call_id}/{owner_epoch}`，attach 拒绝旧 epoch。

start payload 增加 `adapterOwnerEpoch`。现有 Agent 生命周期事件继续通过同一 WebSocket 返回，并在每个事件中回显 `call_id + claim_generation + adapterOwnerEpoch`；处理任何停止或终态操作前以 boot+epoch+有效 lease 校验。旧 epoch 事件必须发送带 `stale_owner` 结果的匹配 ACK 后关闭旧连接，不能静默不 ACK 而让 Agent 永久重发，也不得 kill、start/stop media 或 finalize。若其他 owner-only HTTP 端点仍被调用，则返回稳定 409，不新增一套生命周期 HTTP 回调协议。

analysis 不是 owner-control 操作，继续走稳定 Service，按 `call_id + claim_generation + analysis_id/version` 幂等，避免 owner Pod 消失造成分析丢失。

owner 失租时本地 watchdog 取消媒体任务、关闭 Agent 并尝试停止媒体；新 owner 不 Claim、不 start_media、不恢复旧 Agent。

## 8. owner lost 与停止矩阵

| 场景 | 处理 |
|---|---|
| 未授权 reserved | Scheduler 正常过期释放 |
| 已授权未 originate | 仅核查，不补发 |
| originate 中失租 | 等 originate deadline 并多轮核查；一次 false 不足以释放 |
| ringing/answered/talking | 先写 `ADAPTER_OWNER_LOST` 停止意图，再停止旧通道 |
| 后续 DESTROY | 必须沿用 `ADAPTER_OWNER_LOST`，不得改写为 USER_HANGUP 或运营商故障 |
| 已确认建立且停止 | Call/Contact failed=`ADAPTER_OWNER_LOST`，本期不自动重试、不 failover |
| 停止未知/FS 不可达 | 保持 checking/unknown 和活动关系，等待证据或 review |

`AGENT_SESSION_FAILED`、`ADAPTER_MEDIA_FAILED`、`ADAPTER_OWNER_LOST` 都是持久化停止意图，均优先于普通挂机原因；owner lost 不进入 Trunk 技术故障计数。`session.completed` 继续按现有业务成功语义处理且不自动重试，不与上述失败/停止路径混用。

普通人工/看门狗 `uuid_kill` 是单调停止，可由任意健康 worker 执行；Agent hangup 仍 owner-only。reconcile 一次领取一条，或让租约覆盖整批最坏耗时。

多副本禁用 `review restore_active`。终态 review 通过 epoch 递增取得临时 review 所有权，先写停止意图，再核查、停止和终态；停止失败不得 finalize。

## 9. Trunk controller

controller 使用同镜像独立入口，负责 Gateway XML、killgw/rescan 和周期 health probe。保持专属单写者和 Recreate，不做 controller 自动 leader 接管，避免固定 XML 文件和 ESL 副作用出现 lease 无法覆盖的旧写者竞态。

controller 停止时，周期 health 超过现有 30 秒新鲜度便 fail closed：停止新授权，已有通话继续。`applied_config_revision` 和 health revision 回写必须校验当前 Trunk revision，防止陈旧覆盖。

worker 的每 Call 技术故障/恢复证据仍由 owner 在可靠 DESTROY 上写入，保持 Call 级去重，不产生第二个 Gateway 写者。

## 10. 分阶段实施与验收

### 阶段 1：单副本 owner 数据与事件基础

实现第 4 节字段、索引、schema 升级、授权写入、owner CAS 基础、存量活动 Call owner 初始化、单副本过期 lease 自接管，以及事件 `observed` 状态、稳定身份和最小 owner 即时应用/重试泵。存量初始化与事件泵必须在 `observed` 入口启用前完成，不能出现无人消费的 `observed`。单副本保持现有运行语义，worker 数仍为 1。

验收：SQLite 行为测试、独立 MySQL schema/时间/CAS 测试、既有全量回归；验证续租不改业务版本、初始授权只产生一个 epoch、存量活动 Call 有 owner、过期 lease 可自接管、应用失败保留 observed、事件与状态同事务、同一 FreeSWITCH 事件跨 Adapter boot 的 identity 一致、毒事件按上限隔离且不丢 DESTROY。

### 阶段 2：owner 事件泵与媒体 fencing

实现接管 CAS、本地媒体 watchdog、Agent epoch 回调、Pod-IP 媒体和稳定 analysis Service。所有启动/周期 selector 同步改为 owner-scoped 或 lease 过期后接管，包括 `recover_unacknowledged`、未 ready Session、answered 恢复、check 过期、pending media failure 和 hangup 对账，不得遗漏全局清理路径。

验收：非 owner 只写事实不应用；owner 漏接 ANSWER 时一个周期内恢复且只启动一次媒体；旧 epoch 的数据库写入、Agent 回调和 attach 全部失效；第二个 worker 启动不会清理第一个 worker 的活动 Session。暂停旧 owner 超过租约后，新 owner 接管时，旧媒体任务和旧 Agent WebSocket 已停止，不存在第二个 media attach 或媒体/Agent 双活窗口。

### 阶段 3：controller 分离与停止闭环

从 worker 组合根移出 provisioning 和周期 health；实现 owner lost 停止意图、结果优先级、review/hangup 规则及单条领取。

验收：双 worker 不写 Gateway；owner lost 后 DESTROY 不错误成功、不 failover、不自动重拨；Contact 在可靠停止前不释放；controller 停止后新授权 fail closed。

### 阶段 4：双副本真实验收

- 同一 Call 并发投递两个 worker，只 originate 一次。
- 非 owner 返回 409，Call/Contact 不变。
- 只有非 owner 收到 ANSWER，owner 一个周期内恢复且只启动一次媒体。
- owner 在授权后、originate 中、ringing、answered、talking 被杀，均无第二次 originate。
- owner pause/resume 后旧 epoch 全部写失败，旧 Agent 回调不能挂断。
- owner lost 后 Contact 在 DESTROY 前保持活动，之后不自动产生第二个 Call。
- analysis 在 owner 消失后仍落库；Webhook 不重复，运营商计次不增加。
- controller 暂停/恢复不产生双写或旧 revision 覆盖。

### 阶段 5：生产滚动发布

worker 采用多副本和 RollingUpdate：readiness 先停止新 dispatch，owner 在宽限期内自然结束，超期后通过 lease 接管并按 owner-lost 策略收口。先生产双副本，再按真实容量扩容。

## 11. 兼容与回滚

数据库只扩展，不删除旧字段。回滚代码前必须排空 `observed` 事件和在途接管；旧二进制不识别这些状态。多副本缩回单副本前先 drain，不能直接杀多余 Pod。controller 始终保持一个专属 writer。

回滚部署不能撤销 originate、运营商计次、录音或已发送 Webhook。外部副作用只能依靠核查、幂等和补偿收口。

## 12. 当前实施状态

- [x] 方案与 Codex 评审。
- [ ] 阶段 1：实现、单元测试和 Codex diff 评审已完成；独立 MySQL 实库验收待执行。
- [ ] 阶段 2：owner 事件泵与媒体 fencing。
- [ ] 阶段 3：controller 分离与停止闭环。
- [ ] 阶段 4：双副本真实验收。
- [ ] 阶段 5：生产滚动发布。
