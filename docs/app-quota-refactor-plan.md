# 应用级外呼额度改造计划（临时）

> 状态：临时保存本次讨论结论，供后续改造使用；不是当前实现说明。
> 当前实现仍以 `docs/modules/` 为准。正式实施后，再同步更新正式模块文档并删除本计划。

## 1. 背景

当前外呼额度由全局、SIP 线路、Tenant 线路额度和 Task 共同限制，没有应用级共享额度。

同一个 Robot 应用可以创建多个 Task。每个 Task 单独配置并发和每分钟拨号数，因此多个 Task 的容量可能叠加，无法表达“这个应用整体最多使用多少资源”。

本次改造以应用为业务管理核心，简化额度配置和任务创建。

## 2. 最终目标

业务侧只在 Robot 应用上管理两项额度：

- 最大同时通话数。
- 每分钟最大拨号数。

应用下所有 Task 自动共享这两项额度。最终取消 Task 级额度配置，不再要求用户为每个任务分配并发或速率。

线路、Tenant 线路额度和全局限制继续保留，作为系统资源与安全边界，但不要求业务用户重复配置。

核心原则：

> 应用管业务总量，Task 只管名单和执行，系统负责选路与资源保护。

## 3. 目标使用方式

例如，应用配置为：

- 同时通话最多 10 路。
- 每分钟最多拨号 60 通。

无论该应用下有 1 个还是多个运行中 Task，合计都不能超过这两个上限。

多个 Task 共享容量，不提前把应用额度固定分配给各 Task：

- Task 暂停、完成或没有待拨联系人时，空闲容量可供其他 Task 使用。
- 有待拨联系人的 Task 采用稳定轮转，避免长期只处理同一个 Task。
- 已接通的 Call 不可因调度公平性被抢占。

应用降额只影响后续新拨号，不挂断在途 Call。当前活动 Call 已超过新上限时，停止新增，等待自然释放。

因应用容量或速率不足而暂时无法拨号，属于系统背压，不算联系人失败，不消耗业务重试次数。

## 4. 最终取消的能力

目标方案不再提供：

- Task 自己的并发或拨号速度配置。
- Task 对应用额度的覆盖。
- 固定拆分应用额度给不同 Task。
- Task 权重、预留席位、动态份额或通话抢占。

如果两个业务需要严格的额度隔离，应拆成不同应用分别管理，而不是在同一应用内增加复杂的 Task 分配规则。

## 5. 系统边界

最终仍同时保留以下限制：

- 全局：保护整个部署。
- Trunk：保护供应商线路真实容量。
- Tenant-Trunk Grant：限制 Tenant 在某条线路上的资源使用。
- Robot App：限制一个应用全部 Task 的业务总量。

各层在自己的范围内独立生效。应用有剩余容量，不代表线路一定可用；线路空闲，也不能突破应用额度。

不引入应用×线路额度矩阵。

## 6. 应用额度管理

应用管理页提供独立的额度设置入口：

- 最大同时通话数。
- 每分钟最大拨号数。
- 当前活动 Call 数及额度使用状态。

额度是运行管理配置，不属于 Robot 草稿和发布版本。修改额度不要求重新发布 Robot，也不改变草稿版本。

应用额度采用显式启用：新建、复制和存量应用都默认不设置应用额度。设置页面的表单可预填 10 路并发、30 次/分钟，但只有管理员保存后才生效。

额度管理操作需要权限校验、乐观锁和审计；正常拨号推进速率状态不改变管理版本。

## 7. 调度与拨号规则

保留现有两道拨号栅栏：

1. Scheduler 预留前检查应用共享容量和速率。
2. Adapter 真正拨号前重新检查，防止预留后额度已被其他 Task 使用或管理员修改。

应用并发按 Call 所属 Task 关联到应用统计。`reserved/dialing/ringing/answered/talking/checking/unknown` 都继续占用容量，终态后自然释放。

应用速率第一期沿用平滑拨号间隔，不引入 Token Bucket 或突发容量。供应商如果要求严格的任意 60 秒窗口，后续在对应线路边界单独增加硬限制。

授权成功只消费一次应用速率。重复 dispatch、acknowledge、恢复和事务回滚不重复消费。

授权失败必须保持系统背压语义：普通预留和 failover 都不能因为应用额度不足而错误终态化联系人或消耗业务重试。

## 8. 公平性与性能边界

Task 的最近拨号时间用于轮转。即使后续 Task 不再拥有自己的速率限制，每次成功授权仍必须更新该时间。

以下能力不进入第一阶段：

- 权重公平、预留席位和抢占。
- 200 个以上运行 Task 的完整跨轮游标改造。
- 高 CPM 下的有界批量填充。
- 全局锁架构重构。

这些不影响应用额度正确性，但作为已知性能和公平性限制记录，后续按真实负载单独处理。

## 9. 过渡实施方式

为控制工程量和兼容风险，不直接一次性切换最终形态。

### 阶段一：增加应用共享硬上限

- App 新增可选共享并发和拨号速率；NULL 表示尚未启用。
- Task 创建、响应和现有限制完全不变。
- App 未启用时，系统行为与当前一致。
- App 启用后，Task 原有限制与 App 共享限制同时生效。
- 完成真实 MySQL 并发、锁等待、降额、释放和 failover 验证。

这一阶段先解决多个 Task 叠加突破应用总量的问题，不改变旧客户端。

### 阶段二：切换为应用-only 管理

在应用共享额度运行稳定后：

- 新 Task 不再要求配置额度，全部共享所属应用额度。
- Console 移除 Task 额度填写入口，展示所属应用额度。
- 旧 Task 额度字段进入废弃和兼容阶段，不再作为业务管理入口。
- 公开 API 的旧字段、存量客户端和幂等行为单独制定切换说明；在所有消费者完成升级前，不直接删除或改变旧响应字段类型。
- 尽量等待旧模式下的在途 Task 完成后再切换，避免中途改变其容量语义。

阶段二完成后，业务额度只由应用管理。

## 10. 数据与兼容原则

应用侧需要保存额度配置、下一次可拨号时间和独立管理版本。不为 Call 冗余保存应用 ID，通过 Task 关联应用。

Task 旧字段在过渡期保留，避免无必要的一次性数据库和 API 破坏。最终移除前必须确认：

- 没有运行中的旧模式 Task。
- 没有依赖旧字段创建或读取额度的消费者。
- 回滚不会把应用-only Task 错交给无法识别该模式的旧版本。
- 旧版回滚需要接管时，已明确如何保存或恢复 Task 限制。

## 11. 验收重点

至少验证：

- 同应用多个 Task 的活动 Call 合计不超过应用上限。
- 不同应用、不同 Tenant 不串用额度。
- 最后一个合法并发槽可以正常预留和授权。
- Scheduler 与 Adapter 并发时不超拨。
- 应用额度不能突破 Global、Trunk 或 Tenant-Trunk Grant。
- 应用降额不挂断在途 Call，只阻止超额新增。
- 成功、失败、取消、预留过期和 unknown 人工释放后容量正确释放。
- 多 Task 共享应用速率，重复 dispatch 和事务回滚不重复消费。
- 应用额度不足及 failover 授权失败不增加业务重试次数、不错误终态化联系人。
- 多 Task 能持续轮转，继承应用额度后仍更新 Task 最近拨号时间。
- 额度管理有审计、权限和冲突保护，不影响 Robot 草稿与发布版本。
- 存量未启用应用行为不变；新客户端和旧客户端的切换边界明确。

验证需要覆盖相关单元测试、模拟端到端、独立 MySQL 并发测试、前端测试与构建，以及真实 Fastcall → Adapter 拨号和容量释放链路。

## 12. 当前决策摘要

- 最终只保留应用级业务额度，取消 Task 级额度配置。
- 先以“App 可选共享硬上限、Task 契约不变”作为低风险过渡。
- 多 Task 动态共享，不静态分配。
- 不做应用×线路、权重、预留席位和抢占。
- 保留 Scheduler/Adapter 双栅栏和现有全局串行点。
- 降额不挂断在途 Call，背压不占业务重试。
- 速率先保持平滑拨号，严格窗口和高速率优化后置。

---

## 13. 技术方案总览

改造分为两个独立可验收阶段：

| 阶段 | 业务行为 | Task 契约 | 目的 |
|---|---|---|---|
| 阶段一 | App 可选共享硬上限，与 Task 原限制同时生效 | 完全不变 | 以最小改动获得应用总量控制 |
| 阶段二 | App 成为唯一业务额度，Task 不再执行自己的额度 | 单独发布兼容变更 | 简化为应用-only 管理 |

阶段一必须先完成并稳定运行。阶段二不是阶段一的附带工作，不在同一发布中混入 nullable、继承和旧客户端切换。

## 14. 阶段一：App 可选共享硬上限

### 14.1 数据模型

`robot_app` 新增：

| 字段 | 类型 | 说明 |
|---|---|---|
| `max_concurrent_calls` | `INT NULL` | 应用共享并发；与 CPM 同时为空表示未启用 |
| `calls_per_minute` | `INT NULL` | 应用共享拨号速率 |
| `next_dial_at` | `DATETIME(6) NULL` | 应用级下一次可授权时间 |
| `quota_version` | `BIGINT NOT NULL DEFAULT 1` | 额度管理乐观锁 |

不增加 App `last_dispatched_at`，一期没有对应消费者。不给 Call 增加 `robot_app_id`，不增加冗余计数列。

App 两个额度字段必须同时为空，或同时处于 `1～10000`。ORM 和数据库都保留 `quota_version=1` 默认值，避免既有 fixture 和旧插入路径因新增字段失败。

存量、新建和复制 App 均保持 NULL，由管理员显式启用。设置表单可预填 10 路并发、30 次/分钟，但不在创建时静默生效，避免混合版本和复制路径产生不同默认行为。

`outbound_task` 在阶段一不改字段、不改 nullable、不修改现有额度值。

数据库变更：

- 新增 `deploy/mysql/fastcall_app_quota_upgrade.sql`。
- 更新 `deploy/mysql/fastcall_current_schema.sql`。
- Fastcall 与 Adapter 启动检查增加新 App 必需列。
- 数据库 CHECK 拒绝 App 半配置和越界值。
- 阶段一不修改 Task 的启动检查和数据库约束。

### 14.2 应用管理接口

新增：

```text
PUT /console/api/v1/robot-apps/{app_id}/quota
```

请求包含：

```json
{
  "max_concurrent_calls": 10,
  "calls_per_minute": 60,
  "expected_quota_version": 1
}
```

规则：

- 仅当前 Tenant 的 admin 可修改，写操作要求 CSRF。
- 在 App 行锁内检查 `quota_version`，冲突返回 `APP_QUOTA_VERSION_CONFLICT` / HTTP 409。
- 更新只写两个额度值、`quota_version` 和管理时间，写 `app.quota.update` 审计。
- 不修改 `draft_revision`，不生成 Robot 版本。
- 阶段一允许两个字段同时改为 NULL，表示停用 App 共享限制；Task 自身限制仍独立存在，因此不会产生无上限 Task。前端提供明确的“停用应用额度”操作，不与数值更新混为隐式行为。
- 仅修改并发时不改变 `next_dial_at`。CPM 实际发生变化时，从变更生效时间重新计算一个完整的新间隔，避免降额后仍按旧间隔立即放行；相同 CPM 的重复保存不重置 pacing。
- App 查询增加独立 `quota` 对象；未配置时额度值为 null，不能显示成 0。

代码上拆分为额度管理和拨号 pacing 两个窄更新。既有 `apps.save` 不得写 `quota_version/next_dial_at` 或额度字段，防止草稿、启停和发布路径用旧快照覆盖运行状态。

本期不顺带调整 Publication 的校验和锁范围；通过真实 MySQL 测量管理操作造成的拨号等待。

### 14.3 应用活动容量查询

在共享 Call DAO 增加按 App 查询活动 Call 的能力：

```text
outbound_call.task_id → outbound_task.robot_app_id
```

查询使用既有 `ACTIVE_CALL_STATUSES`，不保存计数余额，不需要手动加减或返还。

使用 `Call.task_id,status` 和 Task 主键完成关联，一期不先增加索引；真实 MySQL 用执行计划和目标数据量验证，出现证据后再优化。

App 聚合计数在 Scheduler/Adapter 的 MySQL 授权路径中使用 `FOR UPDATE` 当前读，避免 REPEATABLE READ 的快照在等待 App 行锁后仍看不到最近提交的活动 Call。新增活动 Call 的互斥由全局串行点和 App 行锁承担；当前读的正确性由真实 MySQL 并发测试验证。Console 单查与批量展示使用普通读，不锁活动 Call。

Console 若展示多个 App 的实时使用量，必须一次分组聚合，禁止在列表中逐 App 查询形成 N+1。

### 14.4 Scheduler 预留栅栏

在 `reserve_dialable` 中增加 App 检查：

1. 按现有方式初始化并锁定 `scheduler_state`。
2. 读取 Task 得到 `robot_app_id`；所有拨号 Task 继续要求 App 存在且 enabled。
3. 按 `app_id + Task.organization_id + Task.tenant_id` 锁定 App 行，包括未配置额度的 App。归属不一致时 fail-closed 并记录数据异常，不能跨 Tenant 占用或限制其他应用容量。
4. App 配置并发时，预留前活动数 `>= App 上限` 则不预留。
5. 配置 CPM 且 `next_dial_at > now` 时不预留。
6. 继续现有 Global、Task、Trunk、Grant 和其他预留检查。

无 App 的历史 Task 继续 fail-closed，即使 Task 带有显式额度也不能因本次改造变成可拨号。

`reserve_dialable` 不能只返回 Call/None。改为带稳定原因的内部预留结果，至少区分 `reserved`、`app_backpressure`、`no_eligible_route` 和现有其他系统原因；不修改公开 API。

`DialScheduler.scan_once` 只有在明确得到 `no_eligible_route` 时，才允许对 pending failover 的父 Call 执行现有结果收口。App 容量或速率背压必须保持 Contact 为 `pending_failover`、父 Call 不变，不创建 child、不增加 `retry_count`。其他既有失败原因的语义不顺带改变。

配置缺失、归属异常与普通容量等待使用不同结构化日志，避免长期 pending 时无法排查。

### 14.5 Adapter 最终授权栅栏

在 `authorize` 中按同一顺序锁 `scheduler_state → App`，再进入现有 Task/Contact/路由锁路径。App 锁查询同样必须匹配 Task 的 Organization 和 Tenant，归属不一致时拒绝授权并记录数据异常。

App 配置并发时，当前 Call 已是 reserved 且包含在聚合计数中，因此：

```text
active_count_including_current > App 上限 → APP_CAPACITY_EXCEEDED
```

不能改成 `>=`。Scheduler 的预留前 `>=` 与 Adapter 的含当前 Call `>` 都是正确边界。

App 配置 CPM 时复查 `next_dial_at`，未到期返回 `APP_RATE_LIMITED`。

授权成功后，在同一个事务内：

- 更新 Call 授权事实。
- 推进 App `next_dial_at = now + 60 / calls_per_minute`。
- 继续推进现有 Task、Global、Trunk、Grant 状态。
- 由最外层 DispatchService 提交；提交后才允许 originate。

App pacing 更新不增加 `quota_version`。事务回滚、重复 dispatch、acknowledge 和恢复不得重复推进 App pacing。

Adapter 内部错误映射为 `APP_RATE_LIMITED` 和 `APP_CAPACITY_EXCEEDED` 均返回 HTTP 429，Fastcall 的 `APP_QUOTA_VERSION_CONFLICT` 返回 HTTP 409。`AdapterDispatchClient` 保留上游结构化错误码，不能全部折叠为 `ADAPTER_DISPATCH_FAILED`；Scheduler、日志和释放路径据此保留真实背压原因。

### 14.6 授权失败与 failover

现有 `ReleaseUnauthorizedReservationUseCase` 对 failover child 使用 `allow_retry=True`，可能根据父 Call 的结果进入业务重试。仅在 Adapter 正常拒绝路径豁免 App 错误还不够：若进程在拒绝后、释放前退出，后续过期恢复仍会看到 failover child 并消耗业务重试。

阶段一采用更小且可持久恢复的语义：**所有 `dial_requested_at IS NULL` 的 failover child 预授权失败统一视为系统重排，不消费业务重试**。任务已取消时仍保留现有 cancelled 收口。

- 普通 reserved Call 继续按现有路径回 pending。
- 未授权 failover child 取消后回普通 pending，不进入父结果驱动的业务重试。
- 后续重新调度生成新的首轮 route attempt，不在同一 failover parent 下重复创建 child，满足现有唯一约束。
- 不再只依赖进程内的 App 错误码；即使 Adapter 崩溃、释放事务失败或 reservation 过期，Scheduler 恢复也得到相同的不占业务重试结果。
- 释放 DAO 接收实际原因；App 背压写对应 `APP_*` 失败码，普通过期才写 `RESERVATION_EXPIRED`，避免排查时丢失事实。

该路径不再保留原失败 Trunk 的排除关系，后续可能重新选择它。一期接受这一简化，依赖既有健康和选路检查；failover 的 Trunk 排除增强后置。

这是有意的行为修正，需要更新原“failover child 授权前失败按普通 retry/final 收口”的测试和正式文档，不能作为无行为变化发布。

必须通过包含 `TEMPORARY_NETWORK_FAILURE` 的 retry policy 验证：`retry_count` 不增加、Contact 不终态化、后续可以正常产生新 Call；故障注入覆盖拒绝后崩溃和释放失败后过期恢复。

### 14.7 锁与写集约束

一期保留 `scheduler_state`，新增活动 Call 的 App 锁统一位于它之后、Task 锁之前：

```text
scheduler_state → Robot App → Task / Contact → 既有路由与 Call 锁
```

真实路径还包含 Tenant、Health、Release 等锁，实施时需记录完整锁图，不宣称既有路径已经全部统一。释放只减少活动容量，不参与新增容量互斥。

通用 App 保存、额度管理、拨号 pacing 分别使用窄写集。不得在授权事务中执行完整 Robot 校验或发布。

记录 App 锁等待、全局授权等待和 `APP_*` 拒绝原因，日志不保存完整号码或通话变量。

### 14.8 阶段一前端与兼容

- App 列表/详情增加额度展示和设置弹窗。
- 409 后重新读取，不自动覆盖。
- Task 创建、详情和 OpenAPI 请求/响应完全不变。
- 不新增 Task 继承、nullable、`quota_mode` 或全接口 `effective_quota`。
- 未启用 App 显示“未设置应用额度”，启用后才影响新预留。
- 阶段一旧代码可以读取新增 App 列，且不存在 Task NULL 的回滚障碍；但旧代码会忽略已配置的 App 上限，不能把“能启动”写成“策略仍生效”。

推荐部署顺序为：先执行 DDL，再部署 Adapter，最后部署 Fastcall API/Scheduler。新 Adapter + 旧 Fastcall 的窗口内 App 均为 NULL，不改变行为；新 Fastcall + 旧 Adapter 不作为可启用 App 额度的支持组合，避免 App CPM 没有最终推进方。

回滚前必须停用相关 App 额度并确认业务可回到仅有 Task/线路限制的状态；若业务要求 App 硬上限持续生效，则禁止回滚到不识别该能力的旧版本。混合版本验收覆盖新 Fastcall/旧 Adapter、旧 Fastcall/新 Adapter、双旧和双新，明确每种组合是否允许启用额度。

## 15. 阶段二：应用-only 实施契约

阶段二使用持久化 `quota_mode=task|app` 区分任务模式，不靠当前 App 是否配置额度反推：

- 存量 Task 回填 `task`，保留原并发和 CPM。
- 旧 OpenAPI 客户端同时显式提交两个额度字段时，继续创建 `task` 模式。
- 两个字段同时省略时创建 `app` 模式，要求 App 已配置额度；只传一个或显式 null 均返回 422。
- `app` 模式的旧额度字段为 NULL，数据库 CHECK 同时约束模式、nullable 和数值范围。
- 响应新增 `quota_mode/effective_quota`；旧字段表示 Task 存储值，应用-only 任务为 null，客户端必须使用 `effective_quota`。
- 已有 Task 的幂等 PUT 先比较存储模式和字段，再决定是否允许新建；App 调额或合法停用不改变已有 Task 的幂等结果。
- 创建 Task 与额度管理共用 App 行锁，防止“创建应用-only Task”和“停用 App 额度”同时成功。
- 存在非终态 `app` 模式 Task 时禁止停用 App 额度，返回 `APP_QUOTA_IN_USE`。

运行面上，`task` 模式保持原容量与 pacing；`app` 模式跳过 Task 容量和 `next_dial_at`，但成功授权始终更新 `Task.last_dispatched_at` 以维持轮转。App 未配置额度时应用-only Task 在创建、启动和最终授权均 fail-closed。

二期部署先执行 DDL，再部署 Adapter，最后部署 Fastcall API/Scheduler。全部组件支持前不得创建 `app` 模式 Task。存在非终态 `app` 模式 Task 时禁止回滚到不识别该模式的旧二进制；旧版本没有可靠的应用-only 调度能力，不能以“还能启动”作为回滚通过。

## 16. 修改位置索引

| 范围 | 主要位置 |
|---|---|
| App ORM/Record | `fastcall_core/infrastructure/orm.py`、`fastcall_core/application/records.py` |
| App 管理与 DAO | `fastcall/application/robot_apps.py`、`fastcall/infrastructure/repositories.py` |
| Console BFF | `fastcall/api/console/routes.py`、`fastcall/api/requests.py` |
| 共享容量查询 | `fastcall_core/infrastructure/outbound_repositories.py` |
| Scheduler | `fastcall/infrastructure/scheduler_repository.py`、`fastcall/application/scheduler.py` |
| Adapter 授权 | `fastcall_adapter/infrastructure/dispatch_repository.py`、`fastcall_adapter/application/dispatch.py` |
| 结构化拨号错误 | `fastcall/infrastructure/dispatch_client.py` |
| 释放与 failover | `fastcall_core/application/reservations.py` |
| 错误映射 | `fastcall/api/errors.py`、`fastcall_adapter/api/errors.py` |
| Schema/启动检查 | `deploy/mysql/`、Fastcall 与 Adapter 的 `infrastructure/database.py` |
| Console | App 管理 feature；阶段一不改 Task feature |
| 正式文档 | 实施行为落地后更新 `docs/modules/FASTCALL.md`、`FASTCALL_CORE.md`、`FASTCALL_ADAPTER.md` |

依赖方向保持 `fastcall` / `fastcall_adapter → fastcall_core`。Adapter 不引入控制面 Repository，core 不引入运行包。

## 17. 分阶段验证与发布门禁

### 阶段一单元测试

- App NULL/启用/停用/半配置；新建和复制均不静默启用，混合版本创建行为一致。
- 额度版本冲突、Tenant/Organization 归属隔离、审计和草稿版本不变。
- CPM 修改后的首个间隔符合“从变更时间重新计算”的约定；仅改并发不重置 pacing。
- 同 App 两 Task 合计并发不超过 App，不同 App/Tenant 不串池。
- App 上限为 1 时，最后一席可预留、含当前计数为 1 可授权，额外候选被拒绝。
- App/Task/Trunk/Grant/Global 任一限制都能独立阻止拨号。
- App pacing 共享、只推进一次，回滚和重复 dispatch 不重复消费。
- App 降额不挂断在途 Call。
- 普通与 failover 的 App 背压均不增加 `retry_count`、不终态化联系人。
- Scheduler 能区分 App 背压与无可用线路；pending failover 在 App 背压下保持父 Call、Contact 和结果版本不变，容量释放后仍可创建唯一 child。
- Adapter 拒绝后崩溃、释放失败和过期恢复仍保持不占业务重试；释放记录保留真实原因。
- 跨 Tenant/Organization 的异常 App 关联在 Scheduler 和 Adapter 均 fail-closed。
- 两个 App 错误经过 Adapter API、DispatchService、DispatchClient 和释放路径后，HTTP 状态、结构化错误码与日志一致。

### 真实 MySQL 验证

- 从旧 schema 执行升级，验证默认值、CHECK 和启动检查。
- 并发 reserve/authorize/release/finalize/review，不超拨、无死锁。
- 并发执行额度修改、草稿更新、发布、成功授权和事务回滚，窄写集不会互相覆盖。
- 记录锁等待基线和目标负载下的 P95/P99；实施前先确认可接受阈值，未达到阈值再考虑独立 runtime 表或 Publication 锁优化。
- 验证旧二进制回滚读取新增 App 字段不受影响。

### 端到端与前端

- 运行相关后端 unit、architecture 和模拟 e2e。
- 运行 Console Vitest 与构建。
- 用真实 Fastcall → Adapter 链路证明额度限制、授权、终态释放和恢复，不以服务启动代替业务验收。

### 阶段二额外门禁

- 所有公开 API 消费者完成升级或隔离。
- 旧模式在途 Task 已排空。
- 新任务只使用 App 额度，Task 旧字段不再影响拨号。
- Task 最近拨号时间持续更新，轮转不回退。
- 回滚演练覆盖应用-only Task，不仅验证代码可以启动。

## 18. 明确不做

本次方案不承担：

- Token Bucket、突发容量或全层严格滑动窗口。
- 应用×线路额度矩阵。
- Task 权重、预留、抢占和固定份额。
- 第一阶段修改 Task 公开契约。
- 第一阶段删除全局 `scheduler_state` 或重构 Publication。
- 没有真实性能证据前新增 runtime 表、缓存、消息队列或新服务。

## 19. Codex 评审记录

本技术方案已由 Codex 对照当前 ORM、Scheduler、Adapter、释放路径、公开 API 和 MySQL schema 做过只读评审。

首次技术评审结论为 `CHANGES_REQUIRED`，不是实现通过。评审确认一期“不改 Task 契约”的收缩方向合理，并指出以下必要修订，本文档已逐项吸收：

- Scheduler 必须区分 App 背压与无可用线路，不能直接对 pending failover 执行父结果收口。
- failover 预授权失败采用统一、不占业务重试的系统重排，覆盖进程崩溃和过期恢复。
- 新建、复制和存量 App 均显式启用额度，不静默使用默认硬上限。
- 回滚区分二进制兼容与策略兼容，明确部署顺序和混合版本门禁。
- App 锁增加 Organization/Tenant 归属校验。
- CPM 修改后的首个间隔有确定规则。
- APP 错误在 HTTP、DispatchClient、日志和释放记录中保留真实原因。
- 二期应用-only 的 Task 模式、公开 API 和回滚不再视为已确定方案，全部留待独立设计。

实际 MySQL 验证还发现：普通聚合计数可能在 REPEATABLE READ 快照中看不到锁等待期间的新增 Call。因此最终实现使用 `FOR UPDATE` 当前读，替代评审稿的普通读建议，并以并发测试证明 App=1 时两个 Task 不能同时预留。

当前状态：**一期与二期均已实施；应用-only 的公开契约、兼容和回滚门禁见第 15 节。**

## 20. 一期实施与验证记录

一期已落地 App 可选共享并发/CPM、独立额度管理与审计、Scheduler/Adapter 双栅栏、MySQL 当前读、结构化背压错误、failover 无业务重试恢复、Console 额度弹窗和数据库升级脚本。Task 的公开请求、响应和数据库契约未改变。

Codex 已对实际 diff 和新增业务文件进行评审，并在重读当前 Scheduler、Adapter 释放与 MySQL 计数实现后给出 **PASS**，未发现剩余 BLOCKER 或 MAJOR。

验证结果：

- 初始目标基线：91 项通过。
- 一期最终相关定向测试：84 项通过。
- Fastcall/Fastcall Core/Adapter/架构与模拟 e2e：262 项通过；另有 1 个既有 e2e 测试仍写入已删除的 `callback_url`，未在本次范围内修复。
- 全量 `tests/unit`：435 项通过；`test_realtime_pre_session_audio.py` 的 pipecat `_observer` 失败为 AGENTS.md 已记录的既有问题。
- 独立 MySQL 8.4：18 项通过，2 项既有 webhook 测试被明确排除；分别是已删除的 `bind_webhook_secret` 调用和缺少现行 `endpoint_id` 的历史插入。
- Console：24 个测试文件、74 项测试通过，TypeScript 检查与 Vite 生产构建通过。
- `git diff --check` 通过；测试用临时 MySQL 容器已清理。

本记录证明一期已实现并通过上述验证，不覆盖真实生产 SIP 压测。

## 21. 二期实施与验证记录

二期已实现持久化 `quota_mode=task/app`、旧 Task 原样回填、OpenAPI 省略额度创建 App 模式、Console 应用-only 创建、统一 `effective_quota`、运行面跳过 Task 限制并保留轮转时间，以及非终态 App Task 的额度停用保护。

Codex 在二期实际 diff 评审中发现了创建/停用竞态、停用后幂等顺序和启动校验缺口。修复后新增真实 MySQL 双线程双顺序竞态、停用后幂等重放、升级与缺失 CHECK 启动拒绝等测试；Codex 复核当前修复给出 **PASS**，未发现剩余 BLOCKER 或 MAJOR。

最终验证：

- Fastcall/Fastcall Core/Adapter/架构相关后端：269 项通过。
- 二期最终全量 `tests/unit`：442 项通过，唯一失败仍为已知的 pipecat `_observer` 问题。
- 独立 MySQL 8.4：20 项通过，2 项既有 webhook 测试按前述原因明确排除。
- Console：24 个测试文件、75 项测试通过，TypeScript 检查与 Vite 生产构建通过。
- `git diff --check` 通过；测试用临时 MySQL 容器已清理。

当前业务目标已经落地：新 Console 任务只使用应用共享额度，旧 OpenAPI 显式额度任务继续保持 Task 模式。未进行生产部署或真实生产 SIP 压测。
