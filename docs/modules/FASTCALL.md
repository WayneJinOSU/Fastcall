# Fast-Call 控制面设计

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

- `api/`：Open API、Admin、Console BFF、Management/Resolve 和健康路由；只处理协议、认证与用例调用。
- `application/`：任务与名单导入、Scheduler、Webhook、Robot 发布、Tenant/凭据/Trunk 管理和查询用例。
- `domain/`：Robot 配置契约、变量、号码、校验和 diff。
- `infrastructure/`：控制面 DAO、UOW、数据库关键结构校验、Adapter/Agent 客户端和 Webhook 安全投递。
- `capabilities/`：Provider 与 Runtime 能力目录；`console/`：React SPA 及构建产物。
- `main.py`、`scheduler_main.py`、`webhook_main.py`、`local_main.py`：分别装配 API、Scheduler、Worker 和本地聚合入口。

启动校验只覆盖运行所需的关键表、列、约束和生成列，不是完整 schema 比对。控制面不持有 ESL 或 FreeSWITCH 配置卷。

## 3. 启动入口与部署

| 场景 | 入口 |
|---|---|
| 生产 API | `fastcall.main:app` |
| 生产 Scheduler | `python -m fastcall.scheduler_main` |
| 生产 Webhook | `python -m fastcall.webhook_main` |
| 本地聚合 | `python -m fastcall.local_main` |

本地聚合使用同一事件循环；任一组件退出或失败时，后台组件被取消并回收，Uvicorn 通过 `should_exit` 正常关闭。不得与独立 Scheduler/Webhook Worker 双跑。

生产 Scheduler/Webhook 使用 `FASTCALL_IMAGE`，Adapter 使用 `FASTCALL_ADAPTER_IMAGE`。生产不使用本地聚合入口。Fast-Call 镜像使用 `requirements-fastcall.txt` 只安装控制面与 core 的实际依赖，不携带 Agent 专用 Provider、RNNoise 或 Pipecat 依赖。

### VPS K3s 一键部署

```bash
cp deploy/compose.env.example deploy/.env.compose
# 填写数据库、Provider、VPS 公网 IP 等配置
./scripts/bootstrap_k8s.sh
```

`bootstrap_k8s.py` 复用 Compose 的环境生成、四个镜像和现有清单，完成镜像构建/导入、namespace/Secret、MySQL、Agent 和 Cell 部署及就绪检查。`FREESWITCH_EXTERNAL_IPS` 未填写时按 Cell 数重复 `FREESWITCH_EXTERNAL_IP`；模型 PVC 必须已经存在。重复执行使用同一入口，`--skip-build` 可复用已导入镜像。

MySQL 使用同名 `mysql-data` PVC，不执行删库、删表或删除 PVC；所需表齐全时跳过初始化，空库或首次导入中断导致缺表时按当前 schema 幂等补齐。启动 K3s Cell 前若 Compose FreeSWITCH 仍在运行，脚本会先检查活动 Call，存在活动 Call 时拒绝切换；无活动 Call 才停止 Compose 电话服务。K3s 自身升级沿用既有 drain/滚动发布，数据库备份与升级 SQL 仍按第 7 节执行。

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

- Admin 查询和 delivery reset 由控制面 Service/DAO 处理。Tenant 启用后，delivery reset 必须经过 Session 或 Tenant-bound credential 的 scope 校验；旧部署级 Admin Token 仅兼容 default Tenant，内部 Admin review 的跨 Tenant 能力不自动延伸到 reset。部署级 `GET/PUT /adminapi/v1/dial-quota` 使用 Admin Token + `X-Actor-Id` 读取和修改全局拨号额度，不开放给组织 owner 或 Tenant admin。
- 每个 Tenant 最多一个 active 主 Token（`kind=tenant`），同时覆盖 Robot management 与外呼 OpenAPI。哈希用于认证，SecretCodec 密文用于 owner/admin 随时复制；创建、轮换、复制响应均 `Cache-Control: no-store`，轮换先撤销旧值再写新值，管理动作写审计。环境 Token 不再自动入库或绕过主 Token。`scripts/sip_quickstart.py` 与 `scripts/sip_trunk_acceptance.py` 优先使用进程显式 Token；未显式设置时通过运行中的 FastCall 容器或 K3s API Pod 读取 `tenant_default` 当前主 Token，环境文件只作后备，因此轮换后无需再同步旧环境 Token。非默认 Tenant 必须显式提供其主 Token。Webhook 签名密钥按 Tenant 加密保存（SecretCodec + AAD=`tenant:{tenant_id}:webhook-secret`），owner/admin 在 Console 生成或轮换，明文只显示一次；旧 env secret 与 `secret_ref` 绑定模型已移除。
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
- **deadline（drain + grace）**：`scheduled_end_at` 到期后 `reserve_dialable` 停止新拨号、重试不再产生；在途通话自然结束后由完成扫描收尾。超过 `deadline + 600s` 宽限仍未结束时，调用 `CancelTaskUseCase` 强制终止，`reason=TASK_DEADLINE_EXCEEDED`（写入 `task.cancelled` webhook payload），deadline 取消路径只写 `call.hangup_requested` 持久化队列，不直接调用 Adapter；同轮后续正常派发仍按既有 HTTP 流程执行。running 与 paused 任务均纳入到期检查。
- **在途看门狗（两阶段）**：`list_stale_active_calls` 按阶段计时——dialing/ringing 用 `dialing_at/ringing_at`（默认 300s）、answered 用 `answered_at`（600s）、talking 用 `conversation_started_at`（3600s），不统一使用 `created_at`，避免误杀正常通话。超时先写**版本化**挂断事件 `call.hangup_requested:watchdog:{call_id}:{state_version}`（带 `observed_status` 与 `expected_state_version`)。超过 `timeout + 120s` 后仍只能等待 Adapter 确认通道终止，不得仅凭事件存在强制 `failed/WATCHDOG_TIMEOUT`；通道仍存活或状态未知时保持 Contact 活动关系和容量并持续告警。每批最多 50 条；`checking` 归 Adapter 独占，`unknown` 不自动关闭。
- **挂断状态栅栏**：Adapter 的 `ReconcileHangupsUseCase` 对看门狗指令先 `get_for_update` 持 Call 行锁，再核对 `observed_status/expected_state_version`；状态已推进（如 ringing 恢复 talking）则标记 `stale` 并丢弃，不执行 `kill_channel`。行锁覆盖状态检查到实际挂断的竞态窗口。deadline/人工取消不携带该栅栏。

### 5.1.2 Contact 持久队列与全局动态额度

本次改造不引入 Kafka、Redis、RabbitMQ 或新的部署组件。`task_contact` 继续作为持久化等待队列，`outbound_call` 只表示一次实际拨号准备或尝试；MySQL 是 Task、Contact、Call、额度和恢复状态的唯一事实源。

**调度职责**：生产仍运行单 Scheduler，但进程内分为维护循环和拨号循环。维护循环负责过期预留恢复、到点 Task/重试提升、Task 完成、deadline 和看门狗，不执行 Adapter 网络调用；长期拨号循环每次最多预留并 dispatch 一个 Call，慢 Adapter 请求不阻塞维护工作。`DialScheduler.scan_once` 保留原有兼容语义：执行一次维护后继续扫描当前批次，直至没有可拨工作、完成一轮或遇到全局背压，因此不承诺最多返回一个 Call。长期 `run()` 分别监护两个循环，任一循环异常退出时整个 Scheduler 退出并交由部署重启。

**单次原子预留**：长期拨号循环按 `last_dispatched_at/created_at/id` 轮转 Task，Task 内按 `next_call_at/import_seq/id` 选择 Contact。每次最多创建一个 `reserved` Call；遇到全局容量或全局速率背压时结束本轮，不再逐 Task 重复失败。Task 扫描使用显式处理 NULL 的稳定 keyset 分页，避免前 200 个长期不可拨 Task 挡住后续 Task。局部线路失败或预留后拒绝时，本轮携带游标继续考察后续 Task/Contact；该公平性是单进程内的 best-effort，不新增持久游标，也不承诺严格全局 FIFO。`pending`、到点提升的 `waiting_retry` 和 `pending_failover` 均保留现有语义。永久禁呼（`expires_at IS NULL`）和解密失败的 Contact 复用 `FailContactUseCase` 进入终态并产生既有结果事件；有到期时间的禁呼保持等待，将 `next_call_at` 推迟到最早到期时间；容量、窗口、线路健康等暂时问题继续等待且不占业务重试次数。未授权 failover 子 Call 继续遵循 core 既有契约：取消预留、回普通 `pending`，后续用新的首轮 Call 重选线路，避免违反 `failover_from_call_id` 唯一约束。

**容量与节拍**：全局并发统计 `reserved/dialing/ringing/answered/talking/checking/unknown`，pending Contact 不占容量；可靠终态释放容量。Scheduler 在创建 Call 前预检，Adapter 在授权时包含当前 reserved 再复核。两级都在 `scheduler_state` 单行锁保护的事务内读取最新额度和活动 Call，避免并发超发。只有 Adapter 写入 `dial_requested_at` 后才推进全局及各级 `next_dial_at`；固定间隔不积累补发额度，滚动 60 秒 CPM 继续生效。已授权结果未知仍进入 checking/unknown，不因队列恢复重复 originate。

**全局动态额度**：`scheduler_state` 扩展 `max_concurrent_calls/calls_per_minute/quota_version/updated_at`。新库和升级库允许额度列暂时为 NULL、`quota_version=0`，CHECK 只允许“两个额度均 NULL 且版本为 0”或“两个 1–10000 的整数且版本至少为 1”。Scheduler 启动时在同一行锁事务内用 `FASTCALL_GLOBAL_MAX_CONCURRENT/FASTCALL_GLOBAL_CALLS_PER_MINUTE` 初始化并置 `quota_version=1`，是环境变量初始化的唯一主体；Adapter 遇到未初始化状态返回 `GLOBAL_QUOTA_UNINITIALIZED` 并 fail closed，管理 GET 只读且无副作用。Admin 可用 `expected_quota_version=0` 显式完成首次配置。初始化后 DB 是唯一运行时额度来源，修改额度不重启 Scheduler 或 Cell。

新增部署级 `GET /adminapi/v1/dial-quota` 与 `PUT /adminapi/v1/dial-quota`，均使用现有 Admin Token + `X-Actor-Id`，不开放给组织 owner 或 Tenant admin，因为该单行额度影响部署内所有 Organization。PUT 同时提交两个 1–10000 的整数及 `expected_quota_version`，响应包含当前活动 Call 数；版本冲突返回结构化 409，更新写 `scheduler.quota.update` 审计。当前没有部署级浏览器身份，因此本期不增加 Console 页面，运维通过 Admin API 在线修改。

调低并发不挂断已有 Call，活动数降到新上限以下前停止新预留；已预留未授权 Call 由 Adapter 按新额度复核。CPM 变化时保留滚动窗口计数，并在配置事务内将 `next_dial_at` 保守设置为 `now + 60/new_cpm`；并发和 CPM 的后续事务均读取新值。上线功能本身按正常版本发布，功能上线后的日常额度调整无需重启。

**数据库与兼容**：新增手工 `deploy/mysql/fastcall_global_quota_upgrade.sql`，并同步当前 schema、ORM 和 Scheduler/Adapter 启动结构校验。发布顺序为：执行加列 DDL → 启动新 Scheduler 初始化当前环境值（或 Admin 显式首次配置）→ 升级全部 Adapter Cell → 确认没有旧 Adapter → 开放 Admin PUT。旧 Adapter 不读取 DB 额度且会按环境变量覆盖 `next_dial_at`，不得与开放在线修改的新系统混合运行。回滚前先停用 Admin PUT，并让所有待回滚 Adapter 的环境变量等于当前 DB 额度，再逐个替换；保留新增列，不执行删列。公开 Task/OpenAPI、Contact 状态、Webhook 和 Adapter dispatch 路径不变。验收覆盖固定节拍、无 burst、容量不足零新 Call、重试/failover、永久与临时禁呼、双循环故障隔离、额度热更新、版本冲突、越权拒绝、旧环境变量初始化及真实 MySQL 并发。

### 5.2 取消

`CancelTaskUseCase` 的顺序：

1. 按期望版本取消 Task。
2. pending Contact 直接取消并生成相应 Outbox。
3. 活动 Call 先校验；未授权 reserved 通过终态事务锁定并写联系人 Outbox；仅当 `hangup_active=true` 时，其余需要挂断的 Call 写 `call.hangup_requested`。
4. 一次提交取消事务。
5. 仅当 `hangup_active=true` 时发送即时 Adapter 通知，最多 10 个并发和 10 秒总截止时间；失败只告警并由对账兜底。
6. 返回既有取消成功响应；相同旧版本的重复请求仍按原版本冲突处理。

### 5.3 Webhook

- 事件生产、按 endpoint fan-out、分析等待和 payload 冻结由 core 统一维护，见 `FASTCALL_CORE.md`；控制面不另建一套事件语义。
- **Worker**：密钥按 `delivery.tenant_id` 从 DB 解密（AAD 与生成/测试路径一致），逐条处理并保留过期租约恢复；body 与 `X-FastCall-Event-Type` 头同时携带 event_type，body 为权威。重试与手动重投沿用冻结的 event_id 和 payload，每次投递生成新 timestamp 并重新计算签名。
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

### 5.3.2 SIP 供应商管理

- `sip_trunk` 直接保存接入参数：`host/port/transport/outbound_proxy/auth_realm/from_domain/register/sip_username/from_user/caller_id_in_from/outbound_plus_replacement`；`sip_trunk_secret` 一对一保存密码密文（AES-GCM + AAD=`sip_trunk_secret:{trunk_id}:password`），只重置不回显。
- 三种认证形态：账号密码注册（如 12voip）、纯 IP 白名单（register=false 无凭据）、免注册 + digest 认证（register=false 有凭据）。`outbound_plus_replacement` 仅在 Adapter originate 前替换被叫前导 `+`（如 `00`），路由仍按原始 E.164。
- 可选路由/身份配置相互独立：信令路由为 `outbound_proxy`，缺省为 `host:port`；鉴权域为 `auth_realm or host`；主叫域为 `from_domain or host`。代理可写 DNS 名或 IPv4，并可省略端口使用 `port`；鉴权域和主叫域不接受端口。Console 高级选项可填写或用空字符串清除，清除后保存为 NULL。普通/SRV 供应商三项留空即保持原行为；只有供应商明确要求时才固定代理，不把代理 IP 用作鉴权域或主叫域，也不全局关闭 SRV。
- **三 revision**：`state_version` 仅乐观锁；`config_revision` 仅在 Gateway 配置字段或密码变化时递增；Adapter 回写 `applied_config_revision`，健康探测回写 `health_observed_config_revision`。enable/drain/disable 不动 config_revision；启用要求已应用、双 revision 匹配且健康新鲜（后端强制）。
- Grant 是 Trunk/Tenant 的全局容量，不含 Cell 维度。Console 的发布与健康投影只纳入 enabled、未 lifecycle drain、心跳新鲜且 FreeSWITCH/dispatch 身份有效的当前 Cell，心跳阈值与 Scheduler 共用 `FASTCALL_CELL_STALE_SECONDS`；发布聚合不依赖健康观测时间，当前 Cell 缺健康行也显示 pending，任一当前 Cell failed 即显示 failed。健康字段另要求观测新鲜，观测窗口与 Scheduler/Adapter 继续统一为 30 秒，不随 Cell 心跳配置拆分。离线、disabled 或 draining Cell 的历史行保留但不参与当前投影，不通过自动物理删除或伪造 applied 修正状态。没有当前目标时显示 health unknown、apply pending，revision/error 为空。启用门槛仍表达“至少一条健康可服务路径”，与全量发布投影分开。
- 线路 Code 自动生成（`trunk-<12hex>`），不在表单暴露；trunk/grant 全部管理动作写审计。

### 5.4 控制台任务创建与工单导入

- Console BFF 提供 `POST /console/api/v1/outbound-tasks`（multipart：任务字段 + 工单文件）与 `POST /console/api/v1/outbound-tasks/import-preview`（只预检不落库）。
- 只允许已发布且启用的机器人；变量定义取**当前发布版本**（不是草稿），与启动时 Resolve 的口径一致。
- `application/contact_import.py` 负责解析与预检：CSV（先 UTF-8-SIG、再 GB18030）与 XLSX（openpyxl `read_only/data_only`）；保留列 `phone`、`customer_contact_id`；其余列即机器人变量 key；未知/重复/空表头、缺 phone 列直接报错；行级错误带行号/列/错误码；变量显式类型转换后走 `validate_contact_variables`（默认值生效）；全文件重复号码与工单号检测；单文件 500 行上限。号码优先按 E.164 校验；无 `+` 的纯数字若已包含默认国家码且构成有效 E.164，也按国际号码接受，无法判断地区的本地号码仍要求显式 `+`。
- `OutboundTasksUseCase.create_with_contacts` 以 `commit=False` 串起创建与导入，单事务提交，失败整体回滚。任务创建（Console 与 OpenAPI）均不再接受 `callback_url/callback_secret_ref`；回调统一按 Tenant 地址广播。
- 前端 `/tasks/new` 向导：基本信息、起止时间（立即/预约）、模板下载（按发布版变量生成）、上传预检预览（行数/错误/重复/脱敏样例）；创建后进详情页手动启动。

## 6. 事务与依赖规则

- `SqlAlchemyUnitOfWork` 组合 core 共享 DAO、Robot DAO 和控制面专用 DAO。
- UOW 与全部 DAO 共享一个 SQLAlchemy Session。
- 最外层 Service/Worker 提交或回滚；Controller 不调用事务方法。
- 查询不提交；DAO 不调用 Service，不决定业务结果。
- `main.py` 装配 Database、UOW factory、crypto、Adapter clients 和应用能力。
- 控制面只依赖 `fastcall_core`，不 import `fastcall_adapter` 或 `collection_agents`。

## 7. 配置与数据所有权

配置以 `FASTCALL_*` 为主，例外为 `DATABASE_URL`、`APP_ENV`、`COLLECTION_AGENT_WS_URL` 和 `COLLECTION_AGENT_HTTP_URL`。Adapter 地址使用 `FASTCALL_ADAPTER_INTERNAL_URL`，Agent 地址使用 `COLLECTION_AGENT_WS_URL` 和 `COLLECTION_AGENT_HTTP_URL`。`FASTCALL_TENANT_RBAC_ENABLED` 控制 Session v3 与 membership 授权；Tenant 创建支持 `disabled/test/allowlist/ga`，`ga` 必须同时启用 RBAC。Tenant code 由系统生成。拨号只按 DB 线路与租户额度选路，运行时代码不读取旧 env/inventory 网关配置；部署示例中的陈旧条目不构成能力。`FASTCALL_GLOBAL_MAX_CONCURRENT/FASTCALL_GLOBAL_CALLS_PER_MINUTE` 只用于 Scheduler 对未初始化 `scheduler_state` 的首次赋值，之后以 DB 动态额度为准。SIP 是当前唯一电话能力，`FASTCALL_SIP_ENABLED=false` 会拒绝启动。

每次启动都要求 `APP_ENV=dev/test/prod`、MySQL PyMySQL URL、七种互不相同的 API/内部 token、至少 32 字符的 Console session secret，以及加密/HMAC key JSON 和 active 版本。Console actor 与密码哈希只在 `console_user` 空表首次初始化时必需，表非空后不再作为登录回退。

当前 schema 以 `deploy/mysql/fastcall_current_schema.sql` 为准，新库直接导入；`deploy/mysql/*_upgrade.sql` 均需在备份后手动执行，不使用 Alembic 或自动迁移。启动只检查关键结构，不保证所有表和列完整。新增字段若改变 Adapter 渲染或终态语义，必须先执行 DDL 并升级全部相关 Cell，再开放控制面配置；混合版本不得把未渲染的 revision 标记为 applied。存在非终态新配额模式 Task 时不得回滚到不能正确解释 NULL 额度的旧二进制。

## 8. 测试与修改指引

主要测试：

- `tests/unit/fastcall/`：API、任务、调度、Webhook、Console、启动。
- `tests/unit/architecture/`：包边界、路由集合、事务所有权、UOW 不变量。
- `tests/integration/test_outbound_e2e`：跨模块模拟闭环。
- `tests/integration/fastcall_mysql/`：真实 MySQL，仅允许独立测试库。

修改公开 API 时同步更新本分册。新增控制面 DAO 不得泄入 core；新增 Adapter 行为不得通过控制面直接操作 FreeSWITCH。

## 9. Robot Config 配置与版本契约

### 9.1 配置内容与 Runtime

配置契约版本为 `robot-app/v1`，一个应用版本保存一份完整 JSON。主要配置块包括：

- `app`：只允许应用 `code/name`；启停状态保存在 `robot_app`，不属于发布 JSON。
- `prompt`：系统 Prompt 和变量引用。
- `variables`：变量 key、类型、必填、敏感、长度、默认值等。
- `asr`：Provider、模型、语言、采样率和 interim 行为。
- `llm`：Provider、模型、temperature、上下文轮次、max tokens、top_p、超时等。
- `tts`：Provider、模型、voice_id、语言、语速、音量、采样率和编码。
- `flow`：欢迎、结束、无响应、语音信箱及完整子字段。
- `call_policy`：打断和最大通话时长。

发布版本只保存变量定义，不保存真实姓名、金额等通话变量值；实际值由每次请求传入。Flow 和其他已知/未知子字段必须完整保存，不能仅保存页面展示的少数字段。可用 Provider、模型和 Runtime 由 capability catalog 决定；密钥只存在于 Agent 部署环境，不进入配置 JSON、管理响应或审计。

Realtime 可识别和编辑草稿，但当前 `remote_runtime_supported=false` 的版本不得发布；Standard 按目录能力发布。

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

Console 现已增加任务列表/详情、联系人、Call、启动/暂停/恢复/取消，以及 Agent 记录读取、全局汇总、按天聚合和 facet 的同源 BFF。任务与 Call 使用显式脱敏 DTO；Agent 数据由 `AgentReportClient` 通过 `COLLECTION_AGENT_HTTP_URL` 和 Agent 内部 Bearer 凭据读取，浏览器不接触内部 Token 或 Agent 数据库。主 Call、Agent 记录与历史对话在页面独立加载，Agent 404、超时和不可用分别映射，不掩盖电话事实。原始 transcript 仅 owner/admin/operator 可读，viewer 返回明确 403；成功读取只审计 Call ID、actor、记录数和截断状态，不写正文，响应 `Cache-Control: no-store`。Agent 列表、汇总、日报和详情仅向 owner 返回成本估算及价格配置；其他 Tenant 角色由 BFF 递归剔除这些字段，页面只展示技术指标。

### 10.2 浏览器认证

- 登录成功后设置带过期时间的 HttpOnly Session Cookie；`SameSite=Lax`，生产必须 `Secure`。
- 写请求要求自定义 CSRF Header，登录接口除外。
- actor 由服务端 Session 取得，浏览器不能通过 `X-Actor-Id` 冒充。
- Session 和浏览器存储不保存内部 Token 或配置草稿。
- 未认证返回 401，CSRF 失败返回 403。
- 单管理员配置为 `FASTCALL_CONSOLE_ADMIN_ACTOR_ID`、`FASTCALL_CONSOLE_ADMIN_PASSWORD_HASH`、`FASTCALL_CONSOLE_SESSION_SECRET`；只保存密码哈希。

**账号、Organization 与 Tenant**：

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
- 编辑页按 Prompt、变量、Runtime、Flow、通话策略进行结构化分段编辑；草稿 API 保存完整对象，切换分段不得丢失未知子字段。
- 保存始终提交完整配置和 revision；冲突时允许查看或重新基于最新草稿编辑，不自动覆盖。
- 历史版本在同一编辑器中只读展示；返回当前草稿时恢复之前编辑状态，回滚不覆盖当前草稿。
- 发布前调用 Validate；重复发布返回已有版本。
- Prompt/Flow 按纯文本渲染，不使用 `dangerouslySetInnerHTML`。

### 10.4 静态资源与单镜像

- `/console/api/v1` 先处理 BFF，`/console/assets` 提供哈希静态资源，`/console/{path:path}` 做 SPA fallback。
- API 404 必须返回 JSON，不能被 SPA fallback 捕获。
- 带哈希的 JS/CSS 长期缓存，`index.html` 使用 `no-cache`；不启用 Service Worker。
- Node 只用于 Docker 构建阶段；Console 静态资源仅由 API 容器的 FastAPI/8766 提供，不运行 Vite/Node 服务，不增加前端 Deployment。Scheduler 和 Webhook 仍是独立进程。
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

- 控制面镜像为 `deploy/Dockerfile-fastcall`；API 清单为 `deploy/k8s/fastcall-api-deploy.yaml`，Scheduler/Webhook 为 `fastcall-outbound-deploy.yaml`，Cell 为 `cell-deploy.yaml`，Agent 为 `collection-agent-deploy.yaml`。
- `FASTCALL_IMAGE`、`FASTCALL_ADAPTER_IMAGE` 和 `COLLECTION_AGENT_IMAGE` 分别对应三个独立镜像。
- 配置以 `FASTCALL_*` 为主，例外为 `DATABASE_URL`、`APP_ENV`、`COLLECTION_AGENT_WS_URL` 和 `COLLECTION_AGENT_HTTP_URL`，不再读取旧 `ROBOT_CONFIG_*` 环境变量。
- Kubernetes 使用 `fastcall-api` 和 `fastcall-secret`；Console 仅接受 `fastcall_console_session`，旧 `robot_config_console_session` 不再用于认证。

## 13. Console 前端实现约束

Console 保持第 10 节的同源 BFF、认证和静态托管契约，不增加前端 Deployment。

### 13.1 技术边界

- 沿用 React 18、React Router、TypeScript strict、Vite、Vitest、Testing Library 和原生 CSS，不新增 UI、状态管理、图表、Tailwind、React Query 或 MSW 依赖。
- 统一 Fastcall Console 和 AppShell，但不把任务、Call、Agent 报表融入 Robot 应用或做成全系统单页。Robot 是配置对象，任务、Call 和 Agent 记录是运行对象。
- 页面使用本地 `useState/useEffect` 获取数据，不建立全局 store。
- 页面手动刷新，不使用 WebSocket 推送或全局前端 store。
- 共享 `api/client.ts` 负责同源 fetch、Session 失效和 CSRF；共享 DTO 和记录读取放在 `api/`，feature 之间不复制请求实现或互相 import 私有组件。
- 组件和 API 返回内容继续纯文本渲染，不使用 `dangerouslySetInnerHTML`，不在浏览器存储内部 Token、完整号码、变量、transcript 或录音。

### 13.2 路由与导航

SPA base 保持 `/console/`：

| 当前路由 | 页面 | 说明 |
|---|---|---|
| `/tasks` | 外呼任务列表 | 默认首页；状态、Robot、搜索和分页可恢复 |
| `/tasks/new` | 新建外呼任务 | 基本信息、起止时间、模板下载和名单预检导入 |
| `/tasks/:taskId` | 任务详情 | 联系人、Call 记录、回调投递（failed 可重投）、只读任务配置和状态操作 |
| `/calls` | 通话记录列表 | Call ID/时间/状态、任务/结束结果五维搜索；行内右侧抽屉快速查看 |
| `/calls/:callId?record=:recordId&from=:source` | 统一 Call 详情 | 主 Call、Agent 记录与 transcript 独立加载；`record` 可选，`from=tasks|reports|calls` 与受校验 return_to 用于导航 |
| `/reports/agent` | 通话技术分析 | 当前 Tenant 汇总、垂直趋势图和每日报表；不含记录明细或 Call 搜索 |
| `/tenants` | Tenant 列表 | owner 创建、停用、恢复和进入 Tenant；服务端名称/Code 搜索、状态筛选和游标分页 |
| `/tenants/:tenantId` | Tenant 详情 | 成员、API 凭据、线路额度三个页签；owner 可编辑既有 Grant 的并发、CPM 和状态，不计入普通成员 |
| `/trunks` | SIP 线路 | owner 管理供应商；服务端线路搜索、管理/健康筛选、游标分页和当前页 Grant 容量聚合 |
| `/callbacks` | 回调设置 | 地址列表（添加/删除/逐地址测试）、密钥生成轮换、最近问题列表、折叠接入说明 |
| `/users` | 全局账号 | owner 创建、分配/转移、重置密码；服务端账号搜索、状态筛选和游标分页 |
| `/apps` | Robot 应用列表 | 当前 Tenant 隔离；服务端名称/Code 搜索、启停/发布筛选、游标分页和全局概览 |
| `/apps/:appId/edit` | Robot 配置编辑 | 保留现有能力，应用导航保持高亮 |

- `/` 和未知路径默认跳转 `/tasks`，`/team` 兼容重定向到当前 Tenant 的 `/tenants/{tenant_id}`，不改变 `/console/api/v1` 的 JSON 404。
- AppShell 分别通过 `navigationGroups()` 和 `breadcrumb()` 维护导航、当前高亮和面包屑，`App.tsx` 单独维护 Routes；导航按角色过滤。
- 顶部切换 Tenant 后保留当前路径和查询参数并重新加载当前页数据；在 Tenant 详情页切换时进入目标 Tenant 的详情，从 Tenant 列表进入时仍显式跳转目标详情。
- `CommandPalette` 提供 `Ctrl/Cmd+K` 快速导航和“新建外呼任务”快捷操作；支持文本过滤、上下键、Enter、Escape、鼠标选择和焦点恢复，不改变实际路由或权限。
- 窄屏使用可关闭的移动侧栏，打开时限制主内容交互并管理焦点，关闭后恢复页面滚动和菜单按钮焦点。
- Agent 报表不另建重复的记录详情页；点击记录进入统一 Call 页并通过 `record` 选中记录。
- `record` 不存在、已不可用或请求失败时，主 Call 不受影响；默认选中首条可用记录并显示记录级错误。
- 直接打开 Call 页时提供明确回退；从任务进入时可依据主 Call 的 `task_id` 返回任务，从报表进入时返回 `/reports/agent`。不得依赖不稳定的内存页面状态才能返回。

### 13.3 页面组件与状态契约

- AppShell 本地维护命令面板和移动侧栏开关；`CommandPalette` 维护查询文本与活动选项，打开时聚焦搜索框并锁定背景滚动，关闭时恢复原焦点，不引入全局 UI store。
- `TaskListPage` 拥有筛选、列表、汇总和分页状态；当前页任务及聚合数据由 BFF 一次返回，前端不循环请求任务详情。
- `TaskDetailPage` 拥有任务、联系人、Call 和配置 Tab 状态。Tab 只组织同一任务的对象，不承担全局导航。
- Tenant 线路额度编辑复用 `PUT /grants/{grant_id}`，携带当前 `expected_state_version`，只提交用户实际修改的并发、CPM 或状态字段；服务端重新校验物理线路总容量，失败时保留弹窗与输入并在弹窗内显示错误。版本冲突后加载最新 Grant 并展示最新值，未修改字段不会覆盖并发管理员的变更；保存请求进行中禁止关闭弹窗。
- `TaskActions` 根据服务端任务状态展示启动、暂停、恢复和取消；写操作携带当前 `expected_state_version` 和 CSRF，进行中禁用重复提交。
- 状态冲突或请求超时后重新读取任务，不自动覆盖、不盲目重发。取消默认 `hangup_active=true`，危险操作二次确认。
- `CallDetailPage` 分别维护主 Call 与 Agent 记录的 loading/success/empty/error 状态，不使用一个聚合 Promise 让任一侧失败拖垮整页。
- `AgentRecordPanel` 按 `call_uuid=call_id` 读取全部来源的记录，支持同 Call 多 `record_id` 和 `claim_generation`；记录缺失只表示暂无或尚未落库。
- `AgentReportsPage` 使用全局时间、Robot 和 Bot 模式筛选，不包含技术记录、精确 Call 或来源筛选。汇总带与垂直图表共享绝对时间边界，每日报表位于所有图之后。
- 趋势图包含会话量、语音信箱占比、平均 Agent 会话、平均轮次、成本、重试重连，以及单张 ASR/LLM/TTS 平均/P50/P80/P95 TTFB 分布图；没有指标切换控件。
- 所有空值显示 `—`，不得把缺失指标渲染成 0；成本显示 USD 估算和缺失计数，TTFB 显示有效轮次样本数、覆盖记录数和截断状态。

### 13.4 请求、URL 与类型规范

- feature API 使用共享 `api<T>()`，请求参数通过 `URLSearchParams` 构造；列表筛选进入 URL，筛选变化清除旧 cursor，分页和浏览器前进后退可恢复。
- 每次请求使用 `AbortController` 或等效请求序号防止慢响应覆盖新筛选；组件卸载后不再更新状态。
- API DTO 保持服务端 `snake_case` 和 UTC ISO 时间，不另建无收益的完整 ViewModel 映射；只有页面派生展示值才在组件内计算。
- 时间由浏览器本地化并明确时区；任务呼叫窗口同时保留任务自身 timezone。数字、时长和成本显式带单位。
- BI 看板使用绝对 UTC `[start,end)` 和固定 Asia/Shanghai 自然日，不提供用户时区选择。自定义日期时间最多 92 个自然日，结束时间不得晚于当前时间；手动刷新推进边界。
- 报表与统一 Call 页共享记录 DTO，但 Call 页必须按 `source=all` 查询，避免默认正式外呼筛选隐藏历史记录。

当前核心 Console BFF 接口（不包含全部管理端点）：

```text
GET  /console/api/v1/outbound-tasks
POST /console/api/v1/outbound-tasks
POST /console/api/v1/outbound-tasks/import-preview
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
GET  /console/api/v1/agent-unassigned-records  # 仅 owner
```

GET 使用 Console Session，写操作额外要求 CSRF。Agent 记录由 Fast-Call BFF 服务端调用 Agent 内部只读 API，浏览器不接触 Agent token、内部地址或 Agent 数据库。

### 13.5 样式与视觉实现

- `tokens.css` 继续维护页面、表面、文字、边框、主色和状态色；`global.css` 只放基础元素、共享布局与已有组件。
- 新 feature 样式分别放入 `tasks.css`、`calls.css`、`agent-reports.css`，使用 `tasks-`、`calls-`、`agent-reports-` 前缀，避免继续向全局样式追加无前缀类名。现有 editor 样式不做无关重写。
- 延续内容优先：浅灰背景、白色侧栏、细边框、圆角和低饱和状态色，当前主色以紫色系为主。登录页使用独立品牌视觉、语音波形和渐变，`experience.css` 集中维护这些增量体验，避免把登录页视觉扩散成第二套业务组件体系。
- `BrandMark` 与 `ShellIcon` 统一品牌和导航 SVG 图标；按钮、卡片、Modal、Select、焦点可见状态和减少动画偏好由共享增量样式覆盖，窄屏继续响应式降级。Modal 层级高于 sticky 顶栏和侧栏；居中弹窗限制在视口高度内并内部滚动，操作区吸底，避免长 Trunk 表单无法保存。
- 当前页标题约 29px，区块标题约 13px，正文与表格以 11–13px 为主；数字右对齐，ID 使用等宽字体。
- 表格先使用语义化 HTML，不提前建立配置驱动的通用 DataTable。布局必须覆盖 1440px 桌面视口，窄屏沿用现有响应式策略，不增加独立移动端应用。

### 13.6 Agent 记录访问边界

组合根显式装配 `COLLECTION_AGENT_HTTP_URL` 和 `AgentReportClient`，不从 WebSocket URL 推导报表地址。Fast-Call BFF 通过 Agent 内部只读 API 获取数据，不跨库查询；Agent 新字段同步更新其当前 MySQL 快照，旧库仍手动升级。

### 13.7 测试与验收

前端测试继续与组件同目录，使用 Vitest 和 Testing Library，mock feature API 或 fetch，不新增测试框架：

- 路由与 Shell：默认首页、应用导航高亮、URL 筛选恢复、非法 `record` 和返回来源；`Ctrl/Cmd+K` 开关、命令过滤与执行、Escape、移动导航焦点恢复及登录页品牌展示。
- 任务：筛选与 cursor、状态按钮、重复提交、409 刷新、取消语义和超时处理。
- BI 报表：全局 Robot/模式、测试通话不落库、日历应用与取消、昨天边界、92 日限制、空库、空样本、样本截断、成本/轮次/重连缺失、NULL 断线和长范围刻度抽样。每日总量只执行一次条件聚合，TTFB 每日最多 1000 条采样记录。
- Call：主 Call 成功/Agent 失败、主 Call 失败/Agent 成功、双侧空态及记录切换，验证两侧互不影响；使用 `source=all` 验证同一 `call_uuid` 的正式、测试和历史 NULL 来源记录均不会因报表默认过滤而消失。
- 安全：渲染内容转义，页面和浏览器存储不出现内部 Token、完整号码、变量、transcript 或录音。

前端修改至少执行：

```text
cd src/fastcall/console
npm test
npm run build
```

后端同步运行 Console、Outbound、Agent 报表、路由集合和架构边界测试。最终通过真实 Fast-Call BFF 在浏览器验收“任务列表 → 任务详情 → Call 详情 → Agent 记录 → 返回来源”，并单独验证 Agent 404、超时和不可用降级；不能只以 import、编译或静态截图代替行为验收。

### 13.8 管理列表搜索与分页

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

## 15. 双账簿计费技术方案与当前实现

本节是小团队阶段的实施计划与实现状态。业务目标是管理员手工创建 Tenant，客户只理解综合通信分钟售价和费用，Organization owner 另外查看线路、AI 成本与毛利。三个阶段均已实现：通信事实投影、国家费率与客户销售账、成本与毛利。第一阶段不建设自助注册、在线支付、钱包、自动充值、授信扣款、正式开票或独立计费服务。

### 15.1 目标、不变量与非目标

- 客户费用按每次 Call 的实际通信秒数折算分钟：`billable_seconds / 60 × 综合分钟售价`；未接听为 0 元，不按整分钟向上取整。
- 每个 Tenant 使用按国家/地区、号码类型、目的地前缀和生效时间区分的综合售价；国家/地区默认价是主要报价方式，特殊号段可用更长前缀覆盖。售价包含线路和标准 AI 服务，客户不感知 ASR/LLM/TTS、Trunk 或供应商。
- 客户账与成本账共享 `call_id` 和同一份通信事实；客户费用可以先形成，成本后补。
- 只有拨号预留时明确标记为 eligible 的正式 Call 才可自动计价。历史、测试、内部和未授权 Call 默认无计费资格，历史补价必须由 owner 显式批准并记录审计。
- 计费、费率、解密或成本同步故障不得阻塞已拨 Call 的 Call/Contact/Task 终态、Outbox 或现有电话事件处理。已配置计费开始时间的 Tenant 在拨号前无法保存计费上下文时应 fail closed，防止产生无资格、无快照的正式通话。
- 不改变现有 OpenAPI、Webhook、Adapter originate/session 协议；Adapter 不获取费率、不计算客户费用或毛利。
- 一个 Tenant 第一阶段只有一种账单币种，首版支持 CNY/USD/EUR；产生费率或费用后不得直接更换币种或账期时区。owner 的报告币种单独配置。缺少汇率的组件暂不计入并显示提醒，不能直接把 USD 与 CNY 相减。
- 异常通信事实、缺失成本、过期估算和缺少汇率的记录暂不计入当前毛利，页面显示排除数量；补齐后自动纳入。排除记录不等于把全部成本视为 0。

### 15.2 当前代码证据与首要缺口

`src/fastcall_core/infrastructure/result_repository.py` 当前以终态处理时钟写 `ended_at=now`，并由同一时钟推导 `duration_sec`；Agent completed、check timeout 和人工 review 都可能触发终态。因此这两个字段继续用于内部状态展示，但不直接作为客户计费证据。

FreeSWITCH 事件已在 `call_event.occurred_at` 保存源事件时间，`src/fastcall_adapter/main.py` 优先使用 `Event-Date-Timestamp`。但 `src/fastcall_adapter/application/telephony_events.py` 在 Call 已终态时提前返回，Agent completed 先于通道结束时会丢失后续通信结束投影。实施第一阶段前必须补齐这一事实链路。

现有 `AgentReportClient` 已支持按时间范围和 cursor 批量读取记录；Agent 的 `total_cost` 是 USD 估算，不能视为供应商实际账单，也不应逐 Call 发起 N+1 请求。

### 15.3 通信事实投影（core 的唯一计费相关改动）

`outbound_call` 增加 `communication_started_at`、`communication_ended_at`、`communication_channel_uuid` 和 `communication_fact_status`，保留现有 `answered_at/ended_at/duration_sec` 的状态语义：

- 一个 Call 首版只允许一个计费通道腿，固定匹配 Call 的 `freeswitch_uuid/origination_uuid`、Cell 和事件流代次。不同 channel、转接或多腿场景不拼接时长，标记待核对。
- `communication_started_at` 取同一通道腿通过当前 Cell/incarnation/owner 校验的 `CHANNEL_ANSWER` 源事件时间。
- `communication_ended_at` 优先取同腿通过相同校验的 `CHANNEL_HANGUP_COMPLETE` 源事件时间；没有该事件时取 `CHANNEL_DESTROY` 源事件时间。结束早于开始、通道身份冲突或来源无法配对时标记异常，不自动定价。
- 只有带有效 FreeSWITCH `Event-Date-Timestamp` 的事件可驱动自动定价；退回接收时钟的记录保持 `fact_pending`，等待可靠证据或人工核查。
- 事实投影在电话状态事务提交后由独立 UOW 执行，或从已持久事件重建；投影失败只留待重试，不回滚电话状态。正常终态与 late terminal duplicate 都可补写通信事实，但不重复推进 Call/Contact 状态、不重发业务事件。
- 同一通道腿的重复事件按源时间、事件序列确定结果，与到达顺序无关。已 `priced` 后若出现会改变时长的新事实，只标记异常并要求显式重算。
- 人工修改 succeeded/failed 结论本身不伪造通信结束时间。历史 Call 默认不回填计费资格；owner 批准补价时仍须从符合上述条件的既有 `call_event` 重建事实，证据不足保持待核对。

`contact_only` failover 续处理不产生新通信事实。retry/failover 的每个 Call 独立计费，未接听尝试为 0 元。

### 15.4 业务边界与模块放置

- `fastcall_core`：只负责上述通信事实投影，不知道售价、客户费用、成本或毛利。
- `fastcall/domain/billing.py`：目的地规范化、最长前缀匹配、计费秒数、金额舍入和毛利选择规则。
- `fastcall/application/billing.py`：费率管理、计费协调、成本同步和月度查询用例。
- `fastcall/infrastructure/billing_orm.py`、`billing_repository.py`：计费表和 DAO，组合进现有控制面 `SqlAlchemyUnitOfWork`，共享同一 Session，不新增隐藏提交。
- `fastcall/api/console/billing.py`：独立 Console BFF 路由；客户 DTO 使用字段白名单，成本和 owner 路由分离。
- `fastcall/scheduler_main.py`：在现有 Scheduler 进程装配独立 `BillingCoordinator` 循环，不耦合 `DialScheduler` 的拨号方法，不增加 Deployment、Kafka、Redis 或 outbox 表。
- Console 增加客户“费用账单”和 owner“成本与毛利”视图，沿用现有本地状态、分页和 RBAC，不增加前端全局 store。owner 首次添加国家、号码类型、前缀、分钟售价和可选接通费时，一并确定账单币种/时区并开通计费；后续费率沿用锁定的账单口径，关闭旧费率通过结束生效区间完成，不提供人工启停。

拨号预留成功后、同一控制面 UOW 提交前，Scheduler 为已配置 `billing_started_at` 的 Tenant 内 eligible Call 创建 `call_charge` 计费上下文：规范化实际客户目的地使用现有 SecretCodec 加密保存密文和 key version，同时保存资格来源。后续计费和显式重算只读取该快照，不重新读取或修改 Contact 电话号码。明文只在受信任进程内短暂用于前缀匹配，不写入日志、响应或审计。预约生效前拨出的 Call 同样建立上下文，最终按实际通信开始时间与 `billing_started_at` 的边界进入 `not_billable` 或正常计价，避免跨生效时刻漏账；未开通 Tenant 的 Call 不创建该上下文，历史补价只能由 owner 显式创建带批准人和证据的快照。

### 15.5 最小数据模型

销售账使用三张表，阶段 2 增加一张汇率快照表；各表均带 `organization_id`，所有查询同时强制 Organization/Tenant scope。Tenant 只增加 `billing_started_at/billing_currency/billing_timezone`，用于计费起点和账期归属，不接受请求体覆盖。`billing_started_at=NULL` 表示未开通，未来时间表示预约，过去时间表示计费中；首次创建费率在同一事务中写入 `max(费率生效时间, 当前操作时间)`，之后不再修改，也不提供暂停或恢复。

`billing_rate`：

- `id`、`tenant_id`、`country_code`、`number_type=any/landline/mobile`、`destination_prefix`、`currency`。
- `unit_price_per_minute DECIMAL(18,6)`、可选 `connection_fee DECIMAL(18,6)`、`effective_from/effective_to`，采用左闭右开区间。
- `created_by/created_at/revision`；`UNIQUE(tenant_id, destination_prefix, number_type, effective_from)`。
- 编辑时锁 Tenant 并检查同前缀、同号码类型区间不重叠。按 `communication_started_at` 选择费率，先匹配号码类型，再按最长目的地前缀选择国家默认价或特殊号段覆盖价；改价通过结束旧区间和新增版本完成，已生效版本不可原地改价。
- 国家/地区是客户报价、配置和汇总的主要维度；E.164 国家码相同的地区必须依靠更具体的行政/号段前缀配置，不能仅凭供应商名称推断国家。线路成本卡可复用相同的国家与前缀结构，但与销售费率分表、分权限管理。

`call_charge`：

- `call_id` 为主键并引用 `outbound_call`，同时冗余 `tenant_id`、`billing_period` 用于 scoped 查询。
- 拨号时固化 `billing_eligible/eligibility_source`，以及 `destination_ciphertext/destination_key_version`；未开通计费的 Call 不创建本记录，历史自动扫描不得凭空创建资格。
- `status = in_progress/fact_pending/rate_required/priced/exception/not_billable`，以及 `reason_code`。
- 通信开始/结束事实、`billable_seconds`、`source_fact_version`。
- `rate_id/country_code/number_type/matched_prefix/unit_price_per_minute/connection_fee/currency/rounding_mode` 完整售价快照。
- `amount_minor BIGINT`、`charge_revision/calculated_at`。
- 月度报告物化时保存 `reporting_amount/reporting_currency/fx_rate_id`；未物化前允许为空，物化后只有显式重算才能更换版本。
- 正时长先向上取整到整秒，再按秒精确计算，最后按客户币种最小单位 `HALF_UP` 一次；未接听直接 `priced` 为 0，无需配置费率。缺费率不能写 0 元。
- 月度归属固定为账单时区中 `communication_started_at` 所在月份。

`billing_cost_entry` 同时支持逐 Call 成本和线路账期对账：

- `entry_key` 唯一，例如 `call:{call_id}:ai:estimated` 或 `trunk:{trunk_id}:{period}:line:reconciled:{source_hash}`。
- `scope_type=call/trunk_period`，以及可空的 `call_id/tenant_id/trunk_id/billing_period`；CHECK 保证 scope 字段组合合法。
- 账期实账另存 `coverage_start_at/coverage_end_at/is_complete/source_call_count/coverage_hash`；完整账单必须覆盖整个声明账期，source_call_count 与该 Trunk 同区间应计 Call 数一致，且不得与其他完整覆盖区间重叠。部分账单或覆盖不一致只能对账，不能替代估算。
- `component=line/ai`、`basis=estimated/reconciled`。
- 原币 `amount DECIMAL(18,6)/currency`，以及 `reporting_amount/reporting_currency/fx_rate/fx_as_of`。
- `source/source_ref/source_hash/revision/recorded_by/recorded_at`，以及报告物化所选 `fx_rate_id`。

同一来源重复导入必须幂等；同一 `source_ref` 出现不同金额时报告冲突，不能静默覆盖。逐 Call 的估算与实际成本可并存，毛利优先采用 reconciled，不能把两者相加。共享 Trunk 且供应商 CDR 无法可靠映射到 Call 时，只记录 `trunk_period` 实际成本，不按号码、时长或费用比例猜摊到 Tenant；只有专属 Trunk 或明确映射才能形成 Tenant 实际毛利。

阶段 2 增加 `billing_fx_rate`：`organization_id/billing_period/base_currency/quote_currency/version/rate DECIMAL(18,8)/source/created_by/created_at`，唯一键为 Organization、账期、币种对和 version。汇率定义为“1 单位原币可兑换的报告币数量”，`reporting_amount=amount×rate`；同一账期的客户收入和成本都使用各自物化的同一 version。已使用汇率不可原地修改，修正通过新增 version 和显式重算完成；重算同时更新客户收入及成本的 `fx_rate_id/reporting_amount`，普通查询不得动态改选其他版本。

成本完整性按事实判定：已 `dial_requested_at` 的正式 Call 预期有线路成本；已接听的正式 Call 预期有 AI 成本，未接听且未启动 Agent 时 AI 为 `not_applicable`。报告逐项展示 `missing/estimated/reconciled/not_applicable`，不能把无 AI 场景与 AI 记录尚未到达混为 0。Call 级报告按组件选择 `Call 实账 > Call 估算`；Tenant 月度报告对完整覆盖该 Tenant 的专属 Trunk 账期实账，可替代对应 Call 线路估算，但不叠加。共享 Trunk 未分配账期实账只进入 Organization 对账并使相关完整性标识为不完整。

第一阶段不新增调整表。正式出账或付款后的更正，再引入不可变账单行和追加调整；当前只允许 owner 显式重算并递增 `charge_revision`，后台重跑不得静默修改已 `priced` 费用。

### 15.6 计费协调、事务与恢复

1. 拨号预留用例在同一控制面事务中创建 Call 和 eligible 计费上下文，并与首次费率开通锁定同一 Tenant 行；首次开通还会为该 Tenant 预留及其他未终态、尚无费用记录的 Call 补建上下文，覆盖预留到正式拨号以及开通前已授权在途 Call 的并发窗口。已配置计费开始时间的 Tenant 若上下文无法保存则整体不授权拨号，未开通 Tenant 不访问计费表。已拨电话的后续计费故障不影响终态。
2. 协调器只扫描已存在且 eligible 的 `call_charge`，再关联已提交终态/unknown Call；没有资格的历史/测试 Call 不进入自动计费。Call 与费用记录共同构成持久待办源，不新增 outbox。
3. 每个 Call 使用独立 UOW 事务，按 `call_id` 锁定费用记录；并发扫描依靠主键和状态版本，保证始终只有一条当前费用。
4. 未接听记 0；已接听缺可靠结束事实记 `fact_pending`；缺适用费率记 `rate_required`；事实和费率齐全才记 `priced`。
5. 单条失败独立回滚并记录有限错误信息，不影响其他 Call 或电话终态。后续扫描负责重试、迟到事实和后补费率；历史补价只能执行 owner 已批准的单独任务。
6. 费率快照一旦定价不随后续调价变化。源事实冲突只标 `exception`，由 owner 明确重算，不在扫描中自动覆盖。
7. 计费协调循环始终运行，`billing_started_at` 是 Tenant 唯一开通条件，不再提供部署级或 Tenant 级静默停止记账开关。`not_billable` 与 `priced` 都参与通信事实版本扫描；事实修正跨过计费起点时，`not_billable` 可重新进入 `fact_pending` 并完成计价，不用 Call 创建时间代替接听事实作最终边界。首次开通补建上下文后仍未获 Adapter 授权、也无线路尝试的取消 Call 归为 `not_billable/DIAL_NOT_AUTHORIZED` 并取消计费资格，不记作 `UNANSWERED`。

### 15.7 成本同步与毛利

AI 成本不做实时同步。第一阶段复用现有 `AgentReportClient.list_records`，按 Tenant、有界时间窗口和 cursor 批量读取 `source=fastcall_outbound`，按 `call_uuid` 聚合同一 Call 的全部记录和 `total_cost`，再写一条 AI estimated 快照。重跑替换同一估算快照而非累加；查不到记录保持缺失，近期记录允许在重叠窗口中重查。只有实际流量证明时间窗口扫描不足时，才扩展 Agent 的批量 `call_uuid` 查询，不作为 MVP 前置条件。

线路成本先支持 owner 手工导入/录入。能唯一映射 `call_id` 或明确通道 UUID 的记录写 call scope；只能映射供应商/Trunk 账期的记录写 trunk_period scope，无法匹配的记录列为未分配。不得直接访问 Agent 数据库。

毛利按 `客户应收 - 选定线路成本 - AI 成本` 计算，并显示 `estimated/reconciled/missing/not_applicable` 与缺失组件。异常或缺项记录暂不计入，使用其余有效记录计算毛利并显示排除提醒；没有任何已定价记录时毛利为空。月度报告使用同一 Organization、账期和报告币种的 `billing_fx_rate` 快照换算客户收入及成本；缺汇率的组件单独排除，不跨币种直接相加或动态换汇。

### 15.8 Console 契约

客户接口使用 `console_session`，Tenant 从 Session scope 获取：

- `GET /console/api/v1/billing/rates`：按国家/地区和号码类型展示当前生效的综合售价。
- `GET /console/api/v1/billing/charges`：按期间和 cursor 查询通信秒数、折合分钟、售价快照、金额和状态；响应包含 `total/next_cursor/previous_cursor`，默认按 Call ID 升序，`before_cursor` 用于 URL 可恢复的上一页。
- Console 使用“费用明细/综合费率”两个本地页签和 20/50/100 条分页选择；owner 另外看到独立的“销售费率/供应商成本费率/线路估算”入口。页码、tab、limit、cursor 均进入 URL，修改账期或条数回到第一页。
- `GET /console/api/v1/billing/summary`：月度分钟数、金额及未定价/待核对数量。

owner 接口使用 `console_owner_session` 或 `console_owner_write_session`，并校验目标 Tenant 属于当前 Organization：

- 费率新增、结束生效区间和显式重算。
- 成本导入、AI 同步触发和汇率录入。
- Tenant/Organization 成本、缺项和毛利查询。

客户响应不得包含 Trunk、供应商、线路成本、AI 分项、汇率或毛利；Tenant admin 直接调用 owner 接口仍为 403。技术分析 BFF 同样按角色过滤：非 owner 的 Agent 列表、汇总、日报和详情不包含 AI 成本估算或 `technical_config.pricing`，只返回技术指标。所有 cursor 绑定资源、Organization/Tenant scope 和查询条件。

### 15.9 分阶段实施与验收

阶段 0（已实现）：完成通信事实和扩展式 DDL。验证 Agent completed 早于通道结束、late CHANNEL_DESTROY、缺失源时间戳、同腿乱序/重复事件、跨 channel 冲突、转接/多腿、unknown 和人工 review；不得伪造结束时间、拼接跨腿时长或改变现有状态机。事实投影故障不得回滚已提交电话状态。

阶段 1（已实现）：完成费率、`call_charge`、协调器和客户账单。至少覆盖：

| 场景 | 预期 |
|---|---|
| 未接听 | 0 秒、0 元，无费率也可定价 |
| 历史/测试/未授权 Call | 无拨号时资格快照，不自动计费；历史补价必须有 owner 批准 |
| 目的地与政策快照 | Contact 后续变化、密钥轮换和显式重算仍使用拨号时快照 |
| 已开通 Tenant 快照失败 | 拨号预留整体不提交；已拨 Call 终态不受后续计费故障影响 |
| 已接听 0/1/59/60/61 秒 | 分别按实际秒数折算，不按整分钟进位 |
| voicemail | 有真实通信事实即正常计费 |
| retry/failover/contact_only | 每次 Call 独立，未接听为 0，contact_only 不重复计费 |
| unknown | 未接听为 0；已接听缺结束事实保持待核对 |
| 缺费率后补录 | `rate_required → priced`，Call 状态不受影响 |
| 重复终态/并发扫描/事务回滚 | 每 Call 始终一条当前费用，可恢复且不重复 |
| 费率变更 | 旧快照不变，新 Call 使用新区间 |
| 国家与号段价格 | 不同国家使用各自分钟价；同国特殊前缀覆盖国家默认价，固话/手机不串价 |
| 月账单 | 待核对和未定价数量明确，不伪装成完整总额 |

阶段 2（已实现）：完成 AI 批量同步、手工 CDR/账期汇率和 owner 成本毛利。验证重复导入、同来源金额冲突、Agent 多记录聚合、缺失与 not_applicable、客户收入及成本的同版本 USD/CNY 物化、汇率修正、完整/部分/重叠账期覆盖及 Call 数校验、Call/专属账期成本选择、共享 Trunk 未分配账单、估算与实际并存以及跨 Organization/Tenant 越权。

每阶段运行对应 core/Adapter/FastCall/Agent 测试、架构边界和真实 MySQL 并发测试；前端运行 Vitest 和生产构建。最终通过真实 BFF 验证 owner 配价、测试外呼、客户账单、成本补录和角色隔离，不能以 import 或编译代替。

### 15.10 兼容、回滚与已知限制

当前产品尚未真实上线，计费模型直接收敛，不保留旧 API、旧 ORM 双读或数据库备份。升级 `fastcall_billing_started_at_upgrade.sql` 会重命名单一开始时间、按最早创建费率重建回填值，并删除 Tenant 与 `call_charge` 的无消费策略版本列；必须在停写窗口同时停止 API、Scheduler、Webhook 和全部 Adapter Cell，执行 SQL 后再以包含共享新 ORM 的镜像启动全部组件，不能让旧 Cell 与新 schema 混合。API、Scheduler 和 Adapter 启动结构校验都要求新 Tenant 字段。回滚通过恢复目标 schema 和代码版本完成，不能依赖已经删除的部署级开关。计费没有外部支付副作用，错误费用通过显式重算/后续调整处理，不能靠 Git 回滚消除。

### 15.11 供应商线路成本自动估算（首版实施范围）

首版只根据供应商成本费率自动形成线路估算，实际 CDR、供应商账单、reconciled 实账选择及人工对账工作流不在本期。只处理已有 `call_charge` 计费上下文的正式 Call；未开通销售计费的 Tenant 不生成线路估算，因此不新增另一套成本资格上下文。普通 Tenant 的接口和页面继续只包含销售费率与应收费用，成本费率、Trunk、估算金额和重试原因只对 owner 开放。

#### 费率与公式

新增 `supplier_cost_rate_version`，按 Organization + Trunk 配置国家、号码类型、目的地前缀、原币、每分钟成本、接通费、最低计费秒数、计费步长、生效区间和不可变版本。只有 `effective_to` 能从空关闭一次，其余业务字段不可修改；新增和关闭均写审计。先按 `communication_started_at` 过滤左闭右开的有效区间，再选择精确号码类型、最长前缀和该优先级下最新生效版本；跨国或同优先级歧义拒绝计算。创建和关闭费率时锁 Trunk 并检查重叠区间。

首版公式固定为 `grid_minimum_v1`：

```text
actual_seconds = answer 到 end 的整数微秒差向上取整到秒
rounded_seconds = ceil(actual_seconds / billing_increment_seconds) × billing_increment_seconds
charged_seconds = max(minimum_billable_seconds, rounded_seconds)
estimated_cost = charged_seconds / 60 × unit_cost_per_minute + connection_fee
```

`billing_increment_seconds > 0`，`minimum_billable_seconds >= 0` 且必须是步长的整数倍；单价和接通费不得为负。金额使用 Decimal，最终仅 `ROUND_HALF_UP` 到 6 位，不使用客户费用的 minor 舍入规则。已接听 0 秒同样应用最低时长和接通费。

线路尝试 `line_attempt_confirmed` 由现有 `ringing_at/answered_at/communication_started_at` 任一非空，或经过 Trunk、origination UUID、Cell/incarnation/channel 校验的 FreeSWITCH create/progress/answer/hangup/destroy 事件证明；校验结果必须在事实产生时持久化，不能用当前注册状态反推历史。`dial_requested_at/dialing_at/dial_acknowledged_at` 只表示控制面授权或 FreeSWITCH 接受异步命令，均不足以证明供应商线路已实际尝试。没有上述证据为 `not_applicable`，仅有请求或授权未知时保持 `fact_pending`。有可靠线路尝试且确认未接听时估算为 0，不收接通费；可靠 answer + end 才正常估算。缺 answer、缺 end、时间冲突或无法确认未接听时为 `fact_pending/exception`，缺费率、缺 Trunk 和事实异常均不得写成 0。扫描只接受 `call_charge.billing_eligible=true` 的正式资格，并校验 Call、Tenant、Organization 和 Trunk 归属一致。

#### 当前估算与持久恢复

新增 `call_line_cost_estimate`，每 Call 一条当前记录，同时承载调度状态和估算结果：

- `status = not_applicable/fact_pending/rate_required/estimated/stale/exception`，以及 `reason_code/retry_count/next_attempt_at/state_version`。
- 实际秒数、供应商计费秒数、原始时间差、完整费率规则快照和选中的费率版本 ID。
- 事实版本、事实语义哈希、计算输入哈希、公式版本和匹配器版本。
- 未舍入金额、最终估算金额、币种、结果 revision、计算时间和计算来源。

首次扫描即可创建状态行，因此缺费率或临时错误也有持久退避状态。`state_version` 在自动状态变化时递增，结果 `revision` 只在有效结果首次形成或 owner 显式重算时递增。自动发现语义变化只冻结原金额并标记 `stale`，不得修改金额或结果 revision；owner 重算才更新结果并原子写入操作者、原因、旧/新 revision、费率版本、完整规则快照、事实哈希、旧/新金额和计算来源。自动任务与 owner 重算都按 `call_id` 锁当前行，唯一键保证每 Call 只有一条当前估算。

现有 Scheduler 扩展独立 UOW 的线路估算扫描，不新增 Deployment，由 `FASTCALL_LINE_COST_ESTIMATION_ENABLED=false` 默认关闭。`line_cost_estimation_state` 在首次启用时持久化启用水位，自动扫描只覆盖水位后的 `call_charge`，重启后继续恢复而不把全部历史当作待办；历史回填只允许 owner 显式执行。通信事实投影在既有 `outbound_call.line_attempt_at` 固化经 Trunk、origination UUID、Cell/incarnation/channel 校验的 create/progress/answer/hangup/destroy 证据，create 后未接听的 Call 也能区分未走线与未接听。

扫描覆盖已具备条件但无估算、到期重试、事实版本或语义哈希变化三类，使用 keyset 分页、完成回绕、有界批量、指数退避上限和确定性抖动；结构性事实冲突进入 `exception` 不自动重试，缺费率和临时错误可恢复。首次估算可在补录费率后自动形成；已有估算不受追溯调价影响，只能 owner 显式重算。answer/end/channel 语义不变时只升级事实版本，语义变化标 `stale` 等待人工命令。估算失败不影响电话、销售账、Outbox 或现有计费协调。

新估算不写入 `billing_cost_entry`，查询直接读取 `call_line_cost_estimate`；旧 `estimated` 仅作为尚无新估算时的历史 fallback，二者不叠加。成本选择固定为完整专属 Trunk 实账或 Call reconciled > 状态为 `estimated` 的新线路估算 > 旧 estimated，覆盖不足或冲突继续显示缺失，不能退回估算。`stale` 只保留用于审计和人工比较，不参与当前成本总额、毛利或完整性计算；owner 重算成功前该 Call 按待重算处理。估算原币复用现有账期 FX 快照物化 `reporting_amount/reporting_currency/fx_rate_id`，缺汇率的组件暂不计入并显示提醒，不跨币种直接相加或动态换汇。历史回填只允许 owner 显式执行。新增估算开关默认关闭，回滚只停止新自动估算，保留已有记录和 owner 查询。

owner BFF 提供成本费率新增/关闭、估算 keyset 分页列表和带原因及期望 revision 的显式重算；所有 cursor 绑定 Organization/Tenant scope，写接口要求 owner + CSRF。页面展示 `fact_pending/rate_required/stale/exception`、重试原因和下次时间，并支持提交重算原因；普通角色访问这些接口返回 403。

#### owner Console 与验收

owner 在账单中分别通过独立的“销售费率”和“供应商成本费率”页签管理客户综合售价与内部成本费率，供应商区域直接展开 Trunk、国家/类型、前缀、分钟成本、接通费、最低秒数、步长和生效时间，沿用现有 `panel`、`data-table`、`record-switch`、表单、按钮、分页、空态和错误组件，不引入第二套视觉。普通 Tenant 只显示“综合费率”，不出现成本页签、成本区域或任何成本字段。费率表单复用全局 `Select`，生效时间使用与通话分析同视觉的单时间日历，支持未来预约、视口内定位和取消不提交。首次添加销售费率会在同一事务中确定账单口径并开通计费，后续新增或关闭费率不改变计费开始时间；关闭最后一条费率后的已接听新 Call 进入 `rate_required`，不得静默停止建账。

验收至少覆盖：已接听 0/1/59/60/61 秒、最低时长与步长组合、接通费只收一次、可靠未接听与未拨出的区别、缺 answer/end、最长前缀与号码类型、跨国歧义、费率版本快照、追溯调价不改旧估算、owner 显式重算及审计、缺费率恢复、事实语义变化、自动任务与人工重算并发、跨 Organization/Tenant 隔离和普通角色 403。前端验证 owner 配置与估算展示、普通角色无成本内容、表格/分页/空态及生产构建；最终执行真实 BFF、数据库和生产页面验收。

客户售价以合同约定的内部通信事实为准，运营商 billsec 差异体现在成本账。AI 成本始终是估算；共享线路实际成本可能只能到 Organization/Trunk 账期。在线支付、钱包、授信冻结、正式不可变发票和自动 CDR 对账均属于后续需求，不在本 MVP 中预建。

本方案经过只读代码审查和 Codex 架构讨论；三个阶段均已实现，并通过 core/Adapter/FastCall/架构测试、前端测试和 Codex 代码评审。
