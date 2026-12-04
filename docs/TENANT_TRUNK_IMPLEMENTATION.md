# Tenant 与自适应线路改进记录

> 状态：功能已实现，完成开发/测试环境验收；生产 GA 与真实运营商外呼仍为 NO-GO。
>
> 本文只记录改进方案、讨论结论、迁移回滚约束和验收证据，不是当前架构事实源。当前行为必须直接维护在 `docs/SYSTEM_ARCHITECTURE.md` 和 `docs/modules/FASTCALL.md`、`FASTCALL_ADAPTER.md`、`FASTCALL_CORE.md`、`COLLECTION_AGENT.md`；只有新增独立运行服务或业务模块时才增加分册。控制面测试不替代真实 SIP/RTP、双向媒体、运营商限速或 AI Provider 配额验证。

## 1. 背景与目标

Fastcall 面向小团队开源部署。当前系统只有一个部署级管理员体系、一个 FreeSWITCH Gateway 和一套部署级 API/加密配置，不支持公司内多个相互隔离的业务团队，也不支持多线路自动选路。

本计划解决两个相互关联的问题：

1. 一个公司内的多个团队需要独立账号、Robot、任务、报表和线路额度。
2. 团队创建任务时不应手选线路；系统应在团队获授权的线路池内自动处理目的地、容量、健康、线路故障和恢复。

最终产品形态为：

```text
Organization（一个公司）
├── Tenant A（团队/工作空间，也是实际隔离租户）
│   ├── 管理员、操作员、只读成员
│   ├── Robot、任务、Call、报表
│   ├── API credential、Webhook secret_ref
│   └── 线路 grant 与额度
├── Tenant B
└── 公司级 SIP Trunk
```

第一期只开放一个 Organization，不开放创建第二家公司。Organization 是未来多公司逻辑隔离的数据边界，不代表第一期已经提供多公司 SaaS 或安全强隔离。

## 2. 范围与产品假设

### 2.1 第一期包含

- 单 Organization、多 Tenant。
- Organization owner、Tenant admin、operator、viewer。
- 普通账号同一时间最多属于一个 Tenant 并只有一个 Tenant 角色；Organization owner 可跨 Tenant，并可显式转移普通账号。
- 公司级 Trunk 与 Tenant 级线路 grant。
- Tenant 内自动选路，普通任务没有线路选择字段。
- 一个 Tenant 通常只在一个国家外呼；每条 Trunk 只有一个必填 `destination_prefix`。
- 静态多 Gateway 部署、inventory 对账和健康观测。
- 授权前自动重选、明确技术故障最多一次授权后故障切换。
- 线路熔断、单 Call 有界恢复探测。
- 日 10,000 次呼叫的控制面容量设计与验证。

### 2.2 明确不包含

- 多 Organization 创建、切换、跨 Organization 报表或 Platform superadmin UI。
- 独立数据库/schema、每 Organization 密钥、数据驻留或故障强隔离。
- 计费、自定义域名、SSO/SCIM。
- Tenant 动态提交 SIP endpoint/secret 并热加载 FreeSWITCH。
- 多目的地最长前缀路由、route group、任务手选线路和复杂权重算法。
- 额度超售、自动借用或 shared burst。
- 多 Adapter ownership、多活 Scheduler、Kafka、Redis 或新服务拆分。
- 递归尝试第三、第四条线路。
- 真实运营商 SIP/RTP 或 AI Provider 容量的默认可用承诺。

### 2.3 术语

- **Organization**：公司边界。第一期只有一个默认值。
- **Tenant**：实际资源隔离边界，可对应一个部门或业务团队，不再另设 Team。
- **Trunk**：FreeSWITCH 中一个 SIP Gateway 及其路由管理策略。
- **grant**：Organization owner 授予 Tenant 使用某条 Trunk 的关系和保障额度。
- **业务重试**：任务 `retry_policy` 控制的 NO_ANSWER、USER_BUSY 等重试。
- **route failover**：明确 Trunk 技术故障后的系统级换线，与业务重试分开。

## 3. 不可破坏的不变量

1. 一个 Call 在 reserve 时固定 `tenant_id` 和 `trunk_id`，Adapter 不得重新搜索线路。
2. 只有当前进程内已经完成“未授权 reserved → 数据库授权提交 → STARTED”的上下文可以发送一次 originate。
3. `dial_requested_at IS NULL` 时的健康、容量或管理状态失败可以释放预留；不消耗业务重试。
4. `dial_requested_at` 提交后，结果未知只能进入 `checking/unknown`，不得换线或补发。
5. route failover 必须由 Scheduler 创建新 Call，Adapter 和电话事件处理器不得直接补拨。
6. 一次 route failover 序列最多“主线路 + 一条备用线路”，不得递归。
7. 普通业务重试创建新 Call，可优先选择其他 Trunk，但只有一条线路时允许仍使用该线路。
8. `draining/disabled` 只阻止未授权的新拨号，不强制挂断已授权或在途 Call。
9. 所有外部读取、修改、取消、导出和聚合必须强制执行 Tenant scope，不能依赖前端隐藏按钮或不可猜测 UUID。
10. Webhook 公开事件类型和现有 payload 契约不变；不能因线路切换重复发送联系人最终完成事件。
11. 没有真实 SIP/RTP、双向媒体和 Provider 配额证据时，生产真实外呼仍为 NO-GO/UNVERIFIED。
12. Tenant admin 只能管理本 Tenant membership，不得通过重置全局密码或停用全局账号影响用户在其他 Tenant 的访问；任何时刻至少保留一名 active Organization owner。
13. 阶段 2 之后只能回滚到仍执行 Tenant scope 的版本，禁止用前 Tenant 镜像恢复全局角色、全局 Token 或无归属查询。
14. 无法确定归属的 Agent 记录必须显式标为 unassigned，不得为了方便查询或旧镜像兼容而默认归入某个 Tenant。

## 4. 改造前证据与实施基线（历史）

- `deploy/freeswitch/entrypoint.py` 当前只从单组 `FREESWITCH_SIP_*` 环境变量渲染一个 Gateway。
- `fastcall_adapter/infrastructure/gateways/esl.py` 当前持有固定 Gateway，生产 originate 固定使用该名称。
- `outbound_task`、`task_contact`、`outbound_call` 当前没有 Organization、Tenant 或 Trunk 字段。
- `robot_app.app_code` 和 `outbound_task.customer_task_id` 当前全局唯一。
- Console 用户角色当前直接保存在 `console_user.role`；Session v2 只有用户和 `auth_version`，没有 Tenant 上下文。
- OpenAPI、Management 等外部 Token 当前为部署级环境配置；Adapter/Agent 内部 Token 也是部署级。
- Agent 报表当前按 `call_uuid/robot_code` 等字段查询，没有 Tenant 归属。
- 调度当前已有全局、Task 并发和速率栅栏，以及授权后结果未知不得补发的基本约束。
- 当前全量测试基线为 `360 passed`，另有 `tests/unit/test_realtime_pre_session_audio.py` 的既有 `_observer` 失败 1 项。该失败不得被算作本计划新增回归，也不得在本计划中顺手修复。

## 5. 事实所有权与运行边界

| 事实 | 唯一所有者 |
|---|---|
| Organization、Tenant、membership、角色 | MySQL / Fastcall 控制面 |
| Trunk 管理状态、目的地、物理容量、Tenant grant | MySQL / Fastcall 控制面 |
| SIP host、port、transport、auth、register、secret、Caller ID、codec | 部署 inventory 和 Secret；FreeSWITCH 与 Adapter 使用同一份经校验的非 Secret inventory 清单，secret 值只进入 FreeSWITCH |
| Trunk code 与 FreeSWITCH Gateway 的关联 | 不可变 `sip_trunk.code == FreeSWITCH gateway name` |
| inventory 是否存在、注册状态、健康观测 | Adapter 观测并写入 `sip_trunk_health` |
| 某次 Call 在 reserve 时选中的 Trunk | `outbound_call.trunk_id`；只有 `dial_requested_at IS NOT NULL` 才计入实际拨号分布，通道事实另由 FreeSWITCH UUID 证明 |
| 任务与联系人归属 | Task 创建时固定，子记录保存相同的不可变归属快照 |
| originate 单次授权 | Adapter |
| reserve、换线和业务重试调度 | Scheduler |

继续保留单 FreeSWITCH、单 Adapter、单 Agent、单 Scheduler 和 MySQL。控制面不直接执行 ESL，FreeSWITCH 不读取业务数据库，Agent 不参与选路。

## 6. 数据模型

以下为逻辑模型；实际列类型、默认值和 DDL 在实施阶段与现有 schema 快照保持一致。所有归属字段在资源创建后不可变。

### 6.1 Organization、Tenant 与成员

**`organization`**

- `id`、`code`、`name`、`status`、`created_at`、`updated_at`。
- 第一期只有一条 `default` 记录，不提供 Organization 创建接口。

**`tenant`**

- `id`、`organization_id`、`code`、`name`、`status`、`created_at`、`updated_at`。
- 唯一键：`(organization_id, code)`。
- `code` 不开放填写，创建时由系统生成 `tenant-<uuid>`；仅作可读标识，不参与路由与认证。
- 索引：`(organization_id, status)`。
- owner 可停用/恢复 Tenant；停用后已有 Session 和 credential 按最新事实失效，owner 列表仍保留 disabled 记录以便恢复。停用采用 Organization → Tenant 锁序串行化，并保护最后一个 active Tenant。

**`organization_membership`**

- `organization_id`、`user_id`、`role`、`status`、`created_at`、`updated_at`。
- 第一期角色只需要 `owner`；普通公司成员通过 Tenant membership 与公司关联，不另设 Organization 普通成员角色。
- 唯一键：`(organization_id, user_id)`。
- 任何时刻至少保留一名 active owner；降级、停用或移除 owner 时必须在锁内计数并保护最后一名 owner。

**`tenant_membership`**

- `tenant_id`、`user_id`、`role`、`status`、`created_at`、`updated_at`。
- 角色：`admin/operator/viewer`。
- 唯一键：`(tenant_id, user_id)`。
- 索引：`(user_id, status, tenant_id)`。
- 普通账号同一时间最多一条 active Tenant membership，并只有一个 Tenant 角色。Tenant admin 只能添加当前未分配的已有账号、移除本 Tenant membership 和修改本 Tenant 角色，不得隐式创建全局账号或转移其他 Tenant 的账号。Organization owner 通过独立账号创建操作生成初始密码；创建账号本身不授予任何 Organization/Tenant membership，添加成员、跨 Tenant 转移和分配 owner 均为独立显式操作。移除 membership 不得停用全局用户，历史 membership 保留为 disabled。

**`console_user`**

- 保留全局身份、邮箱、密码哈希、账号状态和 `auth_version`。
- 不再把全局 `role` 作为授权依据；迁移兼容期后移除该职责。
- 全局 `auth_version` 用于密码重置、账号停用和跨 Tenant 转移；membership 每次请求单独校验。转移后旧 Cookie 由服务端版本校验拒绝，前端收到 401 后清除本地 Cookie 并要求重新登录，不能只依赖浏览器主动删除 Cookie。
- 全局账号停用、他人密码重置和全局用户生命周期只归 Organization owner；用户可修改自己的密码。Tenant admin 不得复用全局用户管理用例操作这些字段。

### 6.2 外部凭据与 Webhook

**`api_credential`**

- `id`、`tenant_id`、`kind`、`name`、`token_hash`、`lookup_prefix`、`status`。
- `created_at`、`expires_at`、`last_used_at`、`created_by`。
- `kind` 至少覆盖现有 OpenAPI/Management 等客户可用能力；Adapter/Agent/Media 内部 Token 不进入该表。
- credential 永久绑定一个 Tenant，不得原地换绑；换绑必须签发新 credential。
- 主 Token 同时保存认证哈希、用于定位的短前缀、加密密文和末四位掩码；owner/Tenant admin 可随时通过复制接口取得完整 Token，敏感响应禁止缓存，普通成员不可复制。
- 索引：`(tenant_id, kind, status)`，并保证 `lookup_prefix` 可唯一定位候选记录。
- Organization owner 和本 Tenant admin 可创建、轮换和撤销本 Tenant credential；Operator/Viewer 不可管理。内部 Adapter/Agent/Media Token 永远不通过该接口管理。
- 当前开发环境不再把旧环境变量 Token 自动入库，也不保留 management/openapi 环境认证分支；只接受数据库中的 Tenant 主 Token，避免双轨认证。

**Webhook 配置**

- `webhook_secret_ref` 必须有 Tenant 归属，可在独立 `webhook_credential` 表中保存 `tenant_id + secret_ref + status`；`secret_ref` 在整个部署中全局唯一，避免跨 Tenant 引用歧义。
- secret 值仍由部署 Secret 管理，数据库只保存引用。
- `webhook_delivery` 增加不可变 `organization_id/tenant_id`，创建 Outbox 时从 Task 派生。
- 创建任务和投递重试都必须校验 secret_ref 与 Task Tenant 一致。
- delivery reset 属于客户数据操作，只能由 Console Session 或 Tenant-bound credential 调用，并通过 delivery→Task 的归属关系校验 Tenant；跨 Tenant 按不存在处理，不能只凭全局 ID。Admin review 的部署级高权限不自动延伸到 delivery reset。旧部署级 Admin Token 在兼容期只能 reset default Tenant；确需平台级强制 reset 时必须另设明确的内部运维接口，不与客户管理接口混用。
- Organization owner 和本 Tenant admin 可管理本 Tenant Webhook `secret_ref` 绑定；实际 secret 值仍由部署侧 Secret 流程提供，数据库和 Console 不保存明文。

### 6.3 Trunk、grant 与健康

> 当前实现更新：供应商接入参数（host/port/transport/register/用户名/密码）已收敛到 Console 与业务库（`sip_trunk` + `sip_trunk_secret`，AES-GCM + AAD）。Adapter 是唯一 Gateway 配置写者（原子渲染 + killgw/rescan + 周期 reconciliation），FreeSWITCH 零网关冷启动，拨号统一按 DB 选路；本节描述的部署侧 inventory/Secret 配置方式已移除，仅作历史设计记录。

**`sip_trunk`**

- `id`、`organization_id`、`code`、`display_name`、`provider`。
- `destination_prefix`：必填数字字符串，不含 `+`；空值不表示全球。
- `admin_status`：`enabled/draining/disabled`。
- `max_concurrent_calls`、`calls_per_minute`。
- `next_dial_at`、`last_dispatched_at`：调度热状态，不递增管理版本。
- `state_version`：只用于管理修改和乐观锁。
- `created_at`、`updated_at`。
- 唯一键：`UNIQUE(code)`，因为同一 FreeSWITCH 部署的 Gateway name 是部署级命名空间；另建 `(organization_id, admin_status)` 索引。`code` 必须匹配 FreeSWITCH Gateway 名称规则且创建后不可变，避免已预留 Call 在拨号前被映射到其他 Gateway。

**`tenant_trunk_grant`**

- `id`、`tenant_id`、`trunk_id`、`status`。
- `max_concurrent_calls`、`calls_per_minute`：第一期为保障额度，不是可超售上限。
- `next_dial_at`、`last_dispatched_at`：grant 级持久化调度状态。
- `state_version`、`created_at`、`updated_at`、`created_by`。
- 唯一键：`(trunk_id, tenant_id)`。
- 索引：`(tenant_id, status, trunk_id)`。
- 同一 Trunk 所有 grant 的保障并发之和不得超过物理并发，保障 CPM 之和不得超过物理 CPM。
- grant 禁止硬删除；使用 `draining/disabled` 停止新授权，保留活动 Call、额度和历史事实。

**`sip_trunk_health`**

- `trunk_id` 一对一。
- `inventory_present`：部署 inventory 的观测结果，不是可编辑配置。
- `health_state`：`unknown/healthy/suspect/unhealthy/recovering`。
- `registration_state`：`reged/unregistered/not_applicable/unknown`。
- `observed_at`、`last_success_at`、`last_failure_at`。
- `consecutive_failures`、`consecutive_successes`。
- `last_error_code`：脱敏、枚举化错误，不保存 SIP 密码或完整被叫号码。
- `unhealthy_reason`：`none/gateway_or_inventory/dial_technical`，由 Adapter 独占写入并持久化；后续后台探测不得覆盖该原因。恢复时据此判断可直接恢复 healthy，还是必须进入 recovering 等待真实呼叫证据。
- `recent_window_started_at`、`recent_technical_failure_count`、`recent_distinct_failure_call_count`。
- `recovering_probe_call_id`、`probe_lease_until`。
- Adapter 独占健康观测与状态转换；Scheduler 只通过 CAS 占用恢复探测字段，Adapter 按结果清理或推进。

### 6.4 Robot、Task、Contact 与 Call

**`robot_app`**

- 新增不可变 `organization_id`、`tenant_id`。
- `app_code` 唯一约束改为 `(tenant_id, app_code)`。
- Version、Release 和审计通过 App 归属；Resolve 不得再按全局 app_code 查询。

**`outbound_task`**

- 新增不可变 `organization_id`、`tenant_id`。
- `customer_task_id` 唯一约束改为 `(tenant_id, customer_task_id)`。
- 不增加任务选线、route group 或 trunk_codes 字段。

**`task_contact`**

- 新增不可变 `organization_id`、`tenant_id`，与所属 Task 一致。
- 新增 `pending_failover_from_call_id`，用于持久化一次待执行 route failover。
- Contact 状态机新增显式 `PENDING_FAILOVER`；只允许共享终态用例执行 `CALLING → PENDING_FAILOVER`，Scheduler 再将该状态预留为 `CALLING`。普通 `CALLING → PENDING` 仍不开放。
- `PENDING_FAILOVER` 还允许由共享终态/取消用例转换为 `WAITING_RETRY/FAILED/CANCELLED`，分别覆盖无候选普通重试、最终失败、任务取消和截止；这些转换及 Outbox 语义必须纳入状态机测试，不能让 Contact 卡在中间状态。
- 保留现有 `(task_id, customer_contact_id)`、号码和导入序号唯一性。

**`outbound_call`**

- 新增不可变 `organization_id`、`tenant_id`。
- 新增 `trunk_id`，历史 Call 和阶段 4 切换前由兼容代码创建的 Call 允许 `NULL`；阶段 4 启用自动选路后，新 Call 在 reserve 时必须非空。
- 新增 `failover_from_call_id`，可空且唯一，防止同一父 Call 生成多个子 Call。
- 新增 `route_attempt_no`，第一期只允许 `1` 或 `2`。
- 新增 `failover_reason`，保存白名单技术原因，不保存敏感 SIP 内容。
- 在现有原始挂机事实之外补充可选、脱敏的结构化 `raw_sip_status`；电话事件 payload 同步保存可靠取得的原始 SIP 状态。无法可靠取得时保持 NULL，不从聚合结果码反推。
- 索引：`(tenant_id, trunk_id, status, created_at)`、`(trunk_id, status, created_at)`、`(tenant_id, status, created_at)`。

Task、Contact、Call 的归属必须在 Application Service 校验一致；Repository 的关联查询也必须带 Tenant 条件，不能仅写入字段后仍按全局 ID 读取。

**`call_blacklist`**

- 新增不可变 `organization_id` 和可空 `tenant_id`。
- `tenant_id IS NULL` 表示 Organization 级合规禁呼，由 Organization owner 管理，对该公司的全部 Tenant 生效；非空表示 Tenant 级禁呼，由对应 Tenant admin 管理。
- Scheduler 和 Adapter 查询必须同时匹配当前 Organization 的共享名单与当前 Tenant 的专属名单，不能继续按部署全局名单阻塞所有公司，也不能让 Tenant 名单影响其他 Tenant。

### 6.5 Agent 记录

Adapter 向 Agent start metadata 增加：

```text
organization_id
tenant_id
robot_app_id
```

Agent 的 `call_record` 持久化相同字段，并增加 `attribution_status=attributed/unassigned/legacy_unassigned`。正式 Fastcall 外呼和当前 Session 的 Console voice test 必须为 `attributed` 且归属字段非空；普通 `/ws-v2` 等没有可靠归属的新记录必须为 `unassigned`，归属字段保持 NULL，不得默认归入 default Tenant。归属字段和状态创建后不可变；MySQL CHECK 同时保证 attributed 三个归属非空、unassigned/legacy_unassigned 三个归属为空。

报表和统一 Call 页使用 `organization_id + tenant_id + robot_app_id` 过滤，不能仅依赖可能重名的 `robot_code`。所有 Agent 查询入口都必须由控制面传入服务端确定的 Tenant/Robot scope，包括 facets、summary、daily、记录列表、按 record ID 读取和统一 Call 页；facets 只能返回本 Tenant 的 robot code，按 record ID 读取也必须校验归属。`unassigned/legacy_unassigned` 不进入普通 Tenant 的列表、聚合、facet 或导出，只允许 Organization owner 通过专用核查入口读取。新 Console voice test 同样写入当前 Session 的 Tenant metadata，不能使用无归属的共享测试记录。

历史正式外呼记录按全局唯一的 `call_uuid` 与 Call 对账回填；历史 Console voice test 在能可靠证明其产生于单 default Tenant 时期时归入 default Tenant。无法可靠归属的历史记录标为 `legacy_unassigned`，不能默认展示给所有 Tenant。

当前控制面不开放 `call_transcript/call_analysis` 读取接口，本计划不新增该接口，也不据此宣称它们已经提供 Tenant 查询能力。未来开放前必须为记录增加不可变归属，或通过已校验归属的 `call_record` 做 scoped join；禁止只凭可能重复的 `call_uuid` 对外读取 transcript/analysis。

## 7. 认证与授权

### 7.1 Console Session

升级为包含以下概念的 Session：

```text
sub、auth_version、active_tenant_id、csrf、exp、nonce、version
```

- Organization 通过 active Tenant 查询得到，不信任浏览器提交的 organization_id。
- 每次请求重新校验用户 active、auth_version 和 active Tenant membership。
- Organization owner 可进入同 Organization 的任意 Tenant，但每次请求也必须重新校验其 active Organization owner membership；其他用户必须有 active Tenant membership。
- 移除 Organization/Tenant membership、停用 Tenant 或切换角色后，旧 Session 在下一次请求按新事实授权。
- 只有 Organization owner 可以切换 Tenant；普通账号只有唯一 active Tenant，不提供其他 Tenant 切换入口。owner 切换使用独立服务端操作并换发 Session/CSRF，不能仅修改本地存储。
- CSRF、Secure Cookie、登录限流和 WebSocket accept 前认证继续保留。

### 7.2 外部 API credential

- credential 认证后直接得到服务端 `organization_id/tenant_id/kind`。
- body、query、header 中的 tenant_id 不得覆盖 credential 归属。
- 撤销或停用后立即拒绝新请求。
- OpenAPI 路径可保持不变，但所有 Repository 调用使用 credential 的 Tenant scope。
- Resolve 若继续作为内部高权限接口，请求必须携带 `tenant_id + robot_code`，服务端按 `(tenant_id, app_code)` 解析，禁止全局 app_code 查询；若开放给 Tenant 自动化，则只接受 Tenant credential，且 tenant_id 必须匹配。旧部署级 Resolve Token 在兼容期只能解析 default Tenant。
- Admin review、Adapter、Agent 等内部高权限 Token 保持部署级，并在运维文档中明确其跨 Tenant 能力。

### 7.3 授权矩阵

| 操作 | Organization owner | Tenant admin | Operator | Viewer |
|---|---:|---:|---:|---:|
| 创建/启停 Tenant、管理 Organization owner | 是 | 否 | 否 | 否 |
| 管理全局用户账号、停用账号、重置他人密码 | 是 | 否 | 否 | 否 |
| 管理本 Tenant membership 和角色 | 是 | 是 | 否 | 否 |
| 管理本 Tenant API credential、Webhook secret_ref | 是 | 是 | 否 | 否 |
| 登记物理 Trunk 策略 | 是 | 否 | 否 | 否 |
| 分配/修改 Trunk grant | 是 | 否 | 否 | 否 |
| 查看本 Tenant grant 状态 | 是 | 是 | 是 | 是 |
| 管理 Robot | 是 | 是 | 否 | 否 |
| 创建和控制任务 | 是 | 是 | 是 | 否 |
| 查看报表 | 是 | 是 | 是 | 是 |

对象不在当前 Tenant scope 时统一按不存在处理；对象在 scope 内但角色不足时返回权限错误，避免泄露其他 Tenant 对象是否存在。全局账号创建、停用和他人密码重置不属于 Tenant scope，必须由 Organization owner 单独授权；账号创建不自动分配 membership，用户修改自己的密码不受该矩阵限制。

## 8. 自动选路与容量事务

### 8.1 默认线路池

普通任务不包含线路配置。Scheduler 对当前联系人执行：

1. 从 Task 得到 Tenant，并解密实际被叫 E.164。
2. 查询该 Tenant 状态为 enabled 的 grant 及关联 Trunk。
3. 要求 Trunk 属于同一 Organization、`admin_status=enabled`。
4. 要求 `destination_prefix` 匹配被叫号码。所有前缀匹配的 Trunk 都进入候选池；不同长度前缀重叠和多条同前缀 Trunk 都是合法线路池配置，不做最长前缀选择，也不把多匹配当作配置错误。
5. 要求 inventory 存在、健康观测新鲜且可选择。
6. 同时检查全局、物理 Trunk、Tenant grant 和 Task 的并发与速率。
7. 优先 `healthy`，其次 `suspect`；`recovering` 只允许占用一个恢复探测 Call。
8. 在候选中按活动并发/保障并发比例、最久未派发、稳定 code 排序，选择一条线路。
9. 创建带 Organization、Tenant、Trunk 快照的 reserved Call。

不使用普通 NO_ANSWER、USER_BUSY 或联系人拒接来惩罚线路。近期技术故障主要用于熔断，不在第一期引入复杂质量评分。

### 8.2 锁顺序

选路和授权事务统一采用：

```text
scheduler_state（需要全局容量或速率锁时）
→ outbound_task
→ task_contact
→ 单个选中的 sip_trunk
→ 对应 tenant_trunk_grant
→ sip_trunk_health
→ outbound_call
```

规则：

- 候选可先无锁读取；选中后只锁一条 Trunk、对应 grant 和一对一健康行。
- 锁定后重查 Tenant、管理状态、inventory、目的地、健康、全部容量和速率；任一失效则本轮不创建 Call，不在同事务尝试第二候选。
- grant 创建、修改、停用和排空也按 Trunk → grant 的顺序锁定，并重新校验保障额度总和；禁止硬删除。
- 技术故障终态、恢复探针 CAS、未授权释放等同时触及聚合和健康行的路径，必须遵循同一相对锁序。可先非锁定读取不可变的 Task/Contact/Trunk ID，再按序加锁；不得先锁 Call 再反向锁健康行，也不能原样沿用只锁 Task → Contact → Call 的旧聚合 helper。
- 后台健康观测只锁 `sip_trunk_health`，不获取 Task/Contact/Call 聚合锁。Adapter 与 Scheduler 只条件更新各自负责的健康字段，不得用不同 ORM 实例整行覆盖；故障计数按 `call_id` 去重，CHANNEL_DESTROY 与 CHANNEL_HANGUP_COMPLETE 不得重复计数。
- ESL、HTTP dispatch 和健康探测都在数据库事务外执行。
- 全局、Task、Trunk、grant 的 `next_dial_at` 只在 Adapter 最终授权事务推进；reserve 只预检，避免双消费。
- 容量计入 `reserved/dialing/ringing/answered/talking/checking/unknown`。
- MySQL deadlock 只允许在事务边界有界重试；授权或 originate 后不得重试事务含义。

### 8.3 目的地约束

- `destination_prefix` 是业务允许范围，不是 SIP endpoint。
- 导入预览时拒绝所有已配置 Trunk 都不覆盖的号码，返回 `DESTINATION_NOT_COVERED`。
- 任务启动时分批复核，不能一次读取和解密全部联系人。
- 暂时 unhealthy 或 disabled 不阻止启动；任务可以等待线路恢复。
- 存在非终态任务时禁止修改会改变覆盖范围的 `destination_prefix`；新增同前缀或重叠前缀 Trunk 不受影响，重叠候选仍按 §8.1 的线路池规则选择。
- 阶段 4 切换前必须按 keyset 分批审计所有非终态联系人的实际 E.164 号码；存在无覆盖号码时阻塞自动选路切换，不按默认国家推断、不静默跳过。存量多国家号码无法由已配置 Trunk 覆盖时，先补充静态 Gateway/Trunk 或等待相关任务收口。
- 其他国家号码必须明确报错，不能静默跳过或进入默认池。

## 9. 健康、故障切换与恢复

### 9.1 后台健康观测

```text
unknown → healthy
healthy → suspect → unhealthy
unhealthy → recovering → healthy
```

- 默认每 10 秒探测，30 秒无新观测视为 stale。
- 连续 3 次指定 Gateway/inventory 失败进入 unhealthy；这类配置或注册故障可由连续 2 次后台观测成功恢复 healthy。
- 因真实拨号技术故障进入 unhealthy 时，后台观测成功只能推进到 recovering，不能直接恢复 healthy；必须由 §9.4 的真实 Call 恢复证据完成恢复。
- `healthy/suspect` 可被选择，healthy 优先；stale 只影响可选择性，不重置持久状态，也不绕过 recovering 的真实呼叫证据要求。
- ESL 连接、认证或 FreeSWITCH 模块故障属于整体观测故障，不更新每个 Trunk 的独立失败计数，只让观测变陈旧并告警。
- 注册型 Trunk 的 `REGED` 只代表注册事实；IP-auth 的配置存在只代表端点配置存在。
- 健康探测使用独立 ESL 连接，不能与 originate、媒体和挂断共享唯一命令锁。

### 9.2 授权前重选

健康、inventory、管理状态、容量或速率检查在授权前失败时：

- 仅在 `dial_requested_at IS NULL` 时释放预留。
- 对普通初始 Call（`route_attempt_no=1`），联系人回到可调度状态，不消耗业务 retry，Scheduler 下一轮可以选其他 Trunk。
- 唯一例外是 route failover 的子 Call（`route_attempt_no=2`）：它只允许一次 reserve，授权前失败也按父 Call 结果进入普通 retry/final 收口，不能再创建同父 Call 的第二个子 Call。
- 全部线路暂时不可用时保持待拨并退避，不制造虚假电话终态。

### 9.3 授权后一次 route failover

只有同时满足以下条件才允许 failover：

- 当前 Call 已有明确终态，没有接听，没有仍可能存活的通道。
- 使用原始 SIP/Q.850 事实，且原因属于明确 Trunk 技术故障白名单。
- 不使用聚合后的 `TEMPORARY_NETWORK_FAILURE` 直接判断，因为未知 cause 可能被映射到该结果。

候选原始原因包括未接听后的 `NETWORK_OUT_OF_ORDER`、`NORMAL_TEMPORARY_FAILURE`、`SERVICE_UNAVAILABLE`、`SWITCH_CONGESTION`、`GATEWAY_DOWN` 和明确的 SIP `502/503/504`。阶段 0 只冻结判断原则、允许使用的原始字段和变更流程；阶段 5 开始前必须用真实 FreeSWITCH 事件逐项验证并冻结最终白名单，之后不得无审查扩大。可靠 Q.850 白名单可以独立使用；需要 SIP 状态分类而 `raw_sip_status` 缺失时不得换线，没有可靠原始事实时保持现有终态或 checking/unknown 语义。

以下结果不得立即 failover：

- `NO_ANSWER`、`USER_BUSY`、`ALLOTTED_TIMEOUT`：只走业务 retry。
- 空号、明确不可重试拒接：直接终态。
- bgapi 超时、连接断开、响应歧义、进程重启、仅观察到无通道：`checking/unknown`。
- 已接听后的 AI、媒体或 Provider 失败：不自动换线。

持久化流程：

1. 父 Call 终态化、Contact 通过专用转换 `CALLING → PENDING_FAILOVER`、写 `pending_failover_from_call_id`，以及该技术故障的健康计数/状态入账在同一事务完成，并校验 Contact `state_version`；所有参与者共享同一 UOW/Session 并遵循 §8.2 锁序。
2. 此时 Contact 的 `result_revision` 不变，不生成联系人最终完成 Outbox，也不消耗业务 retry；普通状态机仍禁止无指针的 `CALLING → PENDING`。
3. Scheduler 后续正常 reserve 子 Call，将 Contact 从 `PENDING_FAILOVER` 转为 `CALLING`，写唯一 `failover_from_call_id` 和 `route_attempt_no=2`，并 CAS 清除 Contact 指针。
4. reserve 事务必须断言父子 Call 的 Task、Contact、Organization、Tenant 完全一致，Trunk 不同，父 `route_attempt_no=1` 且子为 `2`；唯一约束只负责防重，不能替代这些语义校验。
5. 子 Call 排除父 Call 的 Trunk，仍执行完整目的地、健康、容量、CPS、任务截止和 Adapter 授权检查。
6. 第二次仍发生技术故障时不递归，按任务普通 retry_policy 收口。
7. 若没有目的地兼容且未尝试的 provisioned Trunk，父 Call 直接走普通 retry/final。
8. pending failover 只允许一次 reserve 尝试；因无候选、容量、健康或 deadline 无法创建子 Call 时，在同一事务清除指针并按父 Call 结果走普通 retry/final，不无限等待。子 Call 创建后若在授权前失败，也走相同 continuation，不创建第二个子 Call，从而与 `failover_from_call_id` 唯一约束保持一致。
9. 上述收口必须由共享终态用例的明确 continuation 完成；仅在子 Call 最终终结、子 Call 授权前失败或一次性无候选收口时更新 Contact 最终结果、`result_revision` 和 Outbox，并保证这些事实只提交一次，不能在 Controller 或 DAO 中拼接第二次隐式提交。

### 9.4 熔断与恢复探测

- 单个技术故障可以触发一次 failover，但不立即熔断 Trunk。
- 默认同一 Trunk 在 60 秒内有 2 个不同 Call 的白名单技术故障才进入 unhealthy；`GATEWAY_DOWN` 可直接熔断。
- 默认冷却 60 秒进入 recovering，后续失败采用有界退避。
- recovering 时全系统同一 Trunk 最多一个真实 Call 作为恢复探测，不主动为探测创建骚扰电话。
- Scheduler 按 §8.2 的 Trunk → grant → health 相对锁序，在健康行上 CAS 写 `recovering_probe_call_id + probe_lease_until`，不得越过健康行直接锁 Call。
- 所有未授权释放路径必须使用同一个共享 release helper，CAS 清除与当前 Call 匹配的探测占用，覆盖 dispatch 前失败、reserved 过期、任务取消和进程重启；禁止各 DAO 各自实现一套清理逻辑。
- 进程崩溃通过 lease 触发对账；lease 到期本身不是未授权或终态证据。已授权且仍活动的探测 Call 应续租或等待明确结果，不得因 lease 到期再放一个探测 Call；探测 Call 为 unknown 时不得释放后继续拨，必须等待核查或明确终态。只有确认未授权或明确终态的清理路径才能释放该占用。
- 可作为恢复证据：可靠 `CHANNEL_PROGRESS`、`CHANNEL_ANSWER`、明确被叫侧 SIP `486`。
- 不足以恢复：`CHANNEL_CREATE`、单纯 `REGED`、`CALL_REJECTED`、`NO_ANSWER`、`NORMAL_CLEARING` 和普通超时。
- 再次出现白名单技术故障时重新 unhealthy 并退避。

## 10. 管理端与接口

### 10.1 Organization 管理

仅 Organization owner 可访问：

- Tenant 创建、启停和成员分配。
- Organization owner、全局用户账号、账号停用和他人密码重置管理。
- Trunk 策略登记、目的地、容量、启停和排空。
- Tenant Trunk grant 分配和保障额度。
- 全公司运行状态和审计。

Trunk 页面分别展示：

```text
管理状态：enabled / draining / disabled
配置观测：inventory present / missing
健康状态：unknown / healthy / suspect / unhealthy / recovering
注册状态：REGED / unregistered / not-applicable / unknown
容量：活动 Call、物理上限、Tenant 分配额度
电话结果：attempt、answered、AI ready、unknown、技术失败
```

不能把 REGED 显示为“线路可用”或把注册健康当成接通率。

### 10.2 Tenant 管理

- Tenant admin 管理本 Tenant membership、Robot、API credential、Webhook secret_ref、任务和报表，不管理全局账号密码或状态。
- Operator 创建任务、导入名单和执行任务控制。
- Viewer 只读。
- 所有成员只能看到本 Tenant grant 的使用状态，不能查看 SIP 密码或未授权 Trunk。
- 任务创建页不出现线路选择；任务详情分别显示 reserve 选中的 Trunk 分布、实际授权拨号的 Trunk 分布和失败原因，未授权预留不计入实际拨号。

### 10.3 部署侧线路添加

第一期新增物理 Trunk 的流程为：

1. 运维在同一份经校验的非 Secret inventory 清单中添加 Gateway code、endpoint、register/transport 等配置，并通过部署 Secret 提供凭据；secret 值不进入 Adapter 或业务数据库。
2. FreeSWITCH 启动时从该清单渲染多个 Gateway，Adapter 使用同一清单并通过 ESL 对账实际加载结果，禁止两侧维护可能漂移的独立 Gateway 列表。
3. Organization owner 在 Console 登记同 code 的 Trunk 策略；code 创建后不可变。
4. 配置目的地和物理容量，再分配 Tenant grant。
5. 健康检查满足条件后才进入自动线路池。

Console 保存 Trunk 策略不等于物理线路已经可用；动态 endpoint provisioning 和 ESL reload 留待独立设计。

## 11. 兼容与迁移

### 11.1 默认归属

- 创建 `default Organization` 和 `default Tenant`。
- 现有 Robot、Task、Contact、Call 和 Webhook 配置全部归入默认值。
- 现有 owner 成为 Organization owner。
- 现有 admin/operator/viewer 成为 default Tenant 的 admin/operator/viewer。
- 现有部署级外部 Token 绑定 default Tenant；旧调用方路径、ID 和幂等行为保持不变。
- 当前实际 Gateway 的 Trunk 迁移必须由运维显式提供 Gateway code、`destination_prefix`、物理并发/CPM 和 default Tenant grant 额度，不得从 Task `default_country_code` 猜测覆盖范围或容量。同一物理端点需要多个 prefix 时，按“一 Trunk 一 prefix”配置多个静态 Gateway/Trunk code；无法准确提供时继续保持 legacy 单 Gateway 调度，不开启阶段 4。
- 现有部署级 `call_blacklist` 全部迁为 default Organization 的共享名单，即 `tenant_id IS NULL`，保持对现有及新 Tenant 的合规禁呼；确需改为 Tenant 专属的记录必须由 owner 显式审核。迁移前后校验行数和抽样命中结果。

### 11.2 历史事实

- 历史 `outbound_call.trunk_id` 保持 NULL，不回填为猜测事实。
- 新 schema 引入的 route 字段只对新的 Call 生效。
- 旧全局 `app_code/customer_task_id` 值保持不变；删除旧全局唯一约束前必须完成归属回填和重复检查。
- Agent 历史记录按可靠 Call 关系回填；无法归属的记录进入 `legacy_unassigned`。
- 旧 Session 在 Session 版本切换时统一失效并要求重新登录，不伪造 Tenant 上下文。

### 11.3 数据迁移方式

沿用项目“SQL 快照管理、旧库项目外备份并显式升级”的方式，不新增启动时自动迁移。前 Tenant 旧库使用 `deploy/mysql/fastcall_tenant_upgrade.sql` 执行一次性显式升级；该文件只适用于升级前版本，不在当前 schema 上重复执行。真实 MySQL 验收必须覆盖“旧 schema + 存量行 → 显式升级 → 启动校验”，不能只验证全新库快照：

```text
备份 → 扩展表/列 → 回填 default 归属 → 校验行数和重复值
→ 添加新索引/约束 → 切换应用 → 观察 → 最后移除旧约束/旧职责
```

为覆盖“新 schema + 旧镜像”的灰度窗口：

- default Organization/Tenant 使用固定 ID；阶段 1 新增的归属列在数据库中暂时提供这些默认 ID 的非空 `DEFAULT`，或使用等价过渡触发器，保证不知道新字段的旧代码仍能插入 Robot、Task、Contact、Call 和 `webhook_delivery`。
- 阶段 1 必须使用“旧镜像 + 新 schema”实际创建任务、导入联系人、产生 Call，并执行一次联系人终态和 Webhook enqueue，验证包括 `webhook_delivery` 在内没有 NULL 归属或插入失败；切换新代码后再次执行全表 NULL 检查。
- 新代码已经全部改为显式写入并校验归属后，再在收缩阶段移除这些 DB DEFAULT，避免以后遗漏 scope 时静默写入 default Tenant。
- `outbound_call.trunk_id` 在阶段 4 前继续保持可空，不能用 default Trunk 回填兼容期新 Call。

Agent 归属列不使用 default Tenant 的 DB DEFAULT，避免普通 `/ws-v2` 或旧镜像新记录被错误归属。Agent schema 采用受控停写切换：停止新 Agent 会话并等待在途记录落库，扩展 nullable 归属列和 `attribution_status`，部署能显式写入归属的新 Agent，完成历史回填和 NULL/归属校验后再恢复新会话；`attributed` 记录必须通过约束保证归属非空，unassigned 记录保持 NULL。该窗口不使用前 Tenant Agent 写入生产数据，后续回滚也只能回到支持归属规则的 Agent 版本。

每个阶段都要能用 default Tenant 回退到单线路行为，但回滚下限随阶段提高：阶段 2 之前只有生产仍只有 default Tenant 时才允许回前 Tenant 镜像；阶段 2 之后只能回滚到仍执行 Tenant scope、membership 授权和 credential 撤销规则的上一已验证版本，禁止回前 Tenant 镜像。回滚时保留新增列和兼容 DEFAULT，不急于收缩 schema；功能开关只能关闭额外 Tenant 创建、新任务和自动选路，不能重新开放无 scope 的读取、修改、reset 或报表。旧/新 Session 版本不兼容时统一强制重新登录，不能伪造上下文。历史 Agent 未归属记录继续保持 `legacy_unassigned`，新无归属记录继续保持 `unassigned`，不能因回滚重新开放给所有 Tenant 或写入 default Tenant。代码回退不能撤销已经发出的电话，回滚前必须停止新任务并处理在途 Call。

## 12. 分阶段实施

### 阶段 0：契约冻结

- 将本文与当前架构文档中的“现状/规划”链接起来。
- 冻结命名、完整锁顺序、credential 归属、全局用户与 membership 权限、原始故障事实字段及白名单变更流程、迁移回滚下限。
- 最终故障白名单不在本阶段凭空冻结；必须在阶段 5 前取得结构化 Q.850/SIP 事件证据后作为该阶段入口门禁冻结。
- 保留当前测试基线，不修改电话行为。

### 阶段 1：默认归属与兼容迁移

- 增加 Organization、Tenant、membership 和归属字段。
- 回填默认值并绑定旧 Token；旧禁呼名单迁为 Organization 共享名单。
- 收集并校验现有 Gateway 的显式 Trunk prefix、物理容量和 grant 迁移输入；输入不足时不进入阶段 4。
- 保持单 Organization、单 Tenant、单 Gateway 的可观察行为。
- 验收旧 OpenAPI 幂等、旧任务查询、Webhook、历史 Call 和禁呼行为不变。

### 阶段 2：Tenant RBAC 与报表隔离

- 用户身份与 membership 分离，升级 Session；Tenant admin 只管理 membership，全局账号操作归 Organization owner，并保留最后一名 owner 保护。
- 所有 Console/OpenAPI/Resolve/Webhook 查询加 Tenant scope；delivery reset 使用 Session 或 Tenant-bound credential，Admin review 的内部跨 Tenant 能力单独审计。
- 按 §11.3 的受控停写流程迁移 Agent schema。Agent 接收并保存归属，报表按 Tenant + robot_app_id 过滤，普通 `/ws-v2` 新记录显式进入 unassigned。
- 明确 credential/Webhook secret_ref 管理权限和旧 Token 撤销后的唯一事实源。
- 只在测试库创建额外 Tenant 完成全部跨 Tenant 越权验证；生产“创建额外 Tenant”功能开关保持关闭，避免新 Tenant 在 grant 调度生效前落入旧单 Gateway 路径。
- 从本阶段起，回滚候选必须是 Tenant-aware 版本；使用 A/B 相同业务 code 验证候选回滚镜像仍无跨 Tenant 访问。

### 阶段 3：多 Gateway inventory 与健康观测

- 部署侧从统一非 Secret inventory 渲染多个静态 Gateway，Adapter 按同一清单对账，secret 值只进入 FreeSWITCH。
- Adapter 独立连接探测并写健康观测；健康字段定向更新、故障按 Call 去重，并验证 §8.2 的完整锁序。
- Console 提供 Trunk 和 grant 管理，但生产仍只允许 default Tenant，并保持 default Tenant 单线路调度。
- 验证单个 Gateway 缺失不会误伤其他线路，ESL 整体故障不会把所有 Trunk 分别记为故障；真实 MySQL 并发验证健康观测与 Trunk/grant 管理无丢计数或反向锁，probe CAS 和 release 在阶段 5 补全并发验收。

### 阶段 4：Tenant 默认池与授权前重选

- reserve 固定 Trunk，Adapter 按 Call 显式 originate。
- 执行物理 Trunk、grant、Task 和全局容量/CPS。
- 切换前分批审计全部非终态联系人的目的地覆盖，存在无覆盖号码时保持 legacy 调度并阻塞切换。
- 验证线路禁用、容量满、健康失败只在未授权时释放和重选，重叠及同前缀 Trunk 均按合法候选池处理。
- 验证在途 Call 不因 draining/disabled 被挂断。
- 上述验收通过后，只允许在测试环境或生产服务端显式 allowlist 的灰度 Tenant 开放自动选路和创建入口；allowlist 不得由请求体指定。生产全面开放仍保持关闭，等待阶段 6 容量门禁。

### 阶段 5：一次故障切换与熔断恢复

- 入口门禁：结构化 Q.850/SIP 原因快照已落库，逐项事件测试完成，最终故障白名单已按 §9.3 冻结；缺少可靠原始事实时不得换线。
- 使用原始 cause 白名单实现父 Call → pending failover → 唯一子 Call。
- 实现熔断、recovering 单探针、租约和恢复证据。
- 验证重复终态、重复扫描、进程重启和 unknown 均不产生重复子 Call；lease 到期但未确认终态的探针不得重复放号。
- 真实 MySQL 并发验证技术故障计数去重、probe CAS、release 和取消遵循统一锁序。
- 本阶段仍只在测试或 allowlist 灰度 Tenant 验证，不全面开放生产 Tenant。

### 阶段 6：规模与生产门禁

- 调度扫描、重试提升、预约提升和过期预留全部批处理。
- 任务启动变量和目的地预检采用 keyset 分批。
- OpenAPI 分 20 批、每批 500 条导入 10,000 联系人。
- 参考包线：10,000 attempts/8h、峰值 60/min、p95 通道占用 180 秒、25% 余量，对应约 225 活动 Call。
- 至少运行 1 小时控制面负载测试，保持真实活动 Call 占用，而不是让 dispatcher 立即成功返回。
- 最终有效容量取全局、Task、Trunk、grant、FreeSWITCH/RTP、Adapter、Agent 和 ASR/LLM/TTS 配额的最小值。
- 上述控制面容量、批处理、真实 MySQL 并发和回滚候选验收全部通过后，才允许通过受审计的 owner 操作全面打开生产 Tenant 创建开关；此前只允许测试或 allowlist 灰度。
- 不恢复生产 Mock；真实 SIP/RTP、双向媒体、运营商限速和 Provider 配额继续作为独立生产门禁，控制面 GA 不改变其 NO-GO/UNVERIFIED 状态。

## 13. 测试与验收矩阵

### 13.1 越权与认证

- Tenant A credential 使用真实已知 ID 也不能读取、修改、取消 Tenant B 的 App、Task、Contact、Call 或 Webhook。
- body/query/header 不能指定其他 Tenant。
- 两个 Tenant 可使用相同 `app_code/customer_task_id`；同 Tenant 内重复 PUT 幂等，内容变化冲突。
- Tenant admin 不能管理其他 Tenant、分配 Trunk 或超过 grant。
- 普通 Tenant 用户不能访问 Organization 管理接口。
- 移除 Organization/Tenant membership 后旧 Session 立即按新事实授权；owner 进入任意 Tenant 前也必须持有 active Organization owner membership。普通账号被分配到其他 Tenant 前必须先结束原 active membership，不能同时保留两个 Tenant 身份。
- Tenant admin 可以管理本 Tenant membership，但不能停用全局账号、重置他人全局密码或影响该用户在其他 Tenant 的访问；最后一名 active Organization owner 不可降级、停用或移除。
- Agent facets、summary、daily、记录列表、按 record ID 读取、统一 Call 页和导出都不能通过 robot_code、时间或 call_uuid 混入其他 Tenant；新 Console voice test 必须带当前 Tenant metadata。
- 普通 `/ws-v2` 新记录和无法归属的历史记录分别为 unassigned/legacy_unassigned，不进入普通 Tenant 列表、聚合、facet 或导出，只允许 Organization owner 专用核查；Agent 受控停写迁移期间无归属错乱或记录丢失。
- 跨 Tenant Resolve、Webhook secret_ref、delivery reset 和批量接口均覆盖；Admin review 的内部跨 Tenant 能力与 Tenant-bound delivery reset 分别验证。
- Organization 级禁呼对本公司全部 Tenant 生效，Tenant 级禁呼不影响其他 Tenant，其他 Organization 不受任何一方影响；迁移前的全局禁呼号码对 default 和新 Tenant 均保持命中。
- 四角色分别验证 credential 和 Webhook secret_ref 管理权限，明文只显示一次；撤销后请求立即失败，残留环境变量不能绕过数据库撤销事实。
- 旧 Token 只能访问 default Tenant，旧幂等结果不变。
- 使用具有相同 `app_code/customer_task_id` 的 A/B Tenant 验证阶段 2 后候选回滚镜像，所有读取、修改、reset 和报表仍执行 Tenant scope，禁止回前 Tenant 镜像。

### 13.2 选路与容量

- 目的地不符、inventory 缺失、unhealthy、draining、容量满均不能入选。
- `1/1242` 等重叠前缀和完全同前缀均形成合法候选池，按既定容量、最久未派发和稳定 code 排序，不做最长前缀选择，不报配置歧义。
- 多任务竞争同一 Trunk/grant 时不超容量，公平性符合最久未派发规则。
- grant 修改与选路并发时不超售、不死锁；健康更新、技术故障、probe CAS、release 和取消遵循完整锁序，故障计数无丢失且按 Call 去重。
- 锁和并发测试必须使用真实 MySQL；SQLite 测试不能证明 `FOR UPDATE` 和死锁行为。
- 使用显式迁移输入完成现有 Gateway 切换；存量无覆盖号码会阻塞阶段 4，未提供 prefix/容量时不得自动开启选路。

### 13.3 故障切换

- 授权前失败可换线，授权后 unknown 绝不换线。
- 只有原始白名单且明确未接听终态才能创建唯一子 Call；Q.850 与 SIP `502/503/504` 分项使用结构化原始事实验证，缺少所需原始字段或只有聚合 `TEMPORARY_NETWORK_FAILURE` 时不得换线。
- 同一父 Call 的重复终态和并发扫描最多创建一个子 Call，且父子 Task/Contact/Organization/Tenant 一致、Trunk 不同、`route_attempt_no` 只能从 1 到 2；CHANNEL_DESTROY 与 CHANNEL_HANGUP_COMPLETE 不重复计健康故障。
- 第二次技术故障不递归；普通业务 retry 只消费一次额度，无候选收口只生成一次最终结果和 Outbox。
- 子 Call 授权前失败不得创建同父 Call 的第二个子 Call，并与唯一父指针约束保持一致。
- `PENDING_FAILOVER → CALLING/WAITING_RETRY/FAILED/CANCELLED` 均有状态机、取消、截止和 Outbox 测试，Contact 不得停留在中间状态。
- route failover 不重复生成联系人最终完成 Webhook。
- 无备用线路、无容量、子 Call 授权前失败或任务截止时按普通 retry/final 确定性收口。
- recovering 探针为 unknown 时不继续放号；lease、终态和核查路径均能收尾，lease 到期但已授权活动或结果未知的探针不会被重复创建。

### 13.4 可观测性与安全

- 每 Trunk/grant 记录 eligible、reserved、authorized、active、容量拒绝、健康拒绝和预授权释放。
- 记录 registration、probe latency、连续失败、originate 技术失败和 checking/unknown。
- 系统记录 due 堆积、scan p95、MySQL 锁等待、deadlock、ESL 等待和 originate 到 CHANNEL_CREATE 的延迟。
- membership、全局账号、credential、Webhook secret_ref、Trunk/grant 和灰度开关操作记录 Organization、Tenant、actor、对象和结果，审计归所属控制面，不写入 core 或 Adapter。
- 日志、审计、Webhook 和指标不得新增完整号码、SIP 密码、内部 Token、完整 SIP 响应或敏感变量；原始 SIP 状态只保存枚举化代码，不使用 call_id 作为高基数指标标签。

## 14. 回滚原则

- 每阶段先保持 default Tenant + 当前单 Trunk 可运行，再扩大功能；阶段 4/5 的非 default Tenant 只能来自测试或服务端 allowlist。
- 数据采用扩展—回填—切换—收缩，旧约束最后处理；Agent 按受控停写流程切换，不用 default Tenant DEFAULT 掩盖无归属写入。
- 阶段 2 之后只能回滚到 Tenant-aware 的上一已验证制品，禁止回前 Tenant 镜像。回滚候选必须保留 membership 校验、credential 撤销、Agent unassigned 规则和全部 Tenant scope。
- 出现权限问题立即关闭额外 Tenant 创建、新任务和调度，保留 scoped 查询与在途收尾；不能放宽 scope、恢复全局角色/Token 或把所有记录归入 default Tenant 作为修复。
- 出现选路问题可关闭自动选路并回到 default Tenant 单 Trunk grant；非 default Tenant 不得落入 legacy 单 Gateway 路径。已授权和结果未知的 Call 继续按原核查流程处理。
- 旧 Session 版本不兼容时强制重新登录；旧环境变量 Token 不得绕过数据库撤销。代码回退前停止新任务并处理在途 Call，已发出的电话不因回滚而撤销。
- 不回滚或删除历史 Trunk/failover 事实，不用删除记录掩盖重复拨号。
- 真实外呼未经验证时，不以单元测试、服务启动或模拟负载结果宣称生产可上线。

## 15. 完成定义

只有同时满足以下条件，才能宣称本计划实施完成：

- 默认迁移、显式 Trunk 迁移输入、存量目的地覆盖审计、Organization 共享禁呼和全部 Tenant 越权测试通过。
- 全局用户与 membership 权限、最后一名 Organization owner 保护、Tenant-bound delivery reset、credential 撤销和旧 Token 兼容通过。
- 阶段 2 后候选回滚镜像在 A/B 相同业务 code 下仍保持全部 Tenant scope，验证不存在可回前 Tenant 镜像的部署路径。
- 多 Trunk 自动选路、grant 容量、授权前重选和健康行完整锁序通过真实 MySQL 并发测试，故障计数无丢失且按 Call 去重。
- 一次故障切换、唯一子 Call、结构化原始 SIP/Q.850 证据、unknown 禁止补拨和熔断恢复通过行为测试，最终白名单已在阶段 5 前冻结。
- Agent 报表隔离、unassigned/legacy_unassigned 核查边界、受控 schema 迁移、Webhook 幂等和旧 API 兼容通过。
- 目标单元测试与全量回归通过；既有无关失败单独列出。
- 10k 控制面容量门禁有真实结果和指标，且在生产 Tenant 创建全面开放前通过；此前仅有测试或 allowlist 灰度证据。
- 文档将规划状态更新为当前实现，并记录未验证项。
- 真实运营商与 AI 媒体若仍未验收，继续明确标记生产 NO-GO，而不是以本计划的控制面完成替代。

## 16. 实施与验收记录（2026-12-03）

### 16.1 当前实现

- 固定 default Organization/Tenant、账号创建制、Organization owner 与 Tenant membership 分离；Session v3、Tenant 切换、启停和即时撤权均已接入。
- Robot、任务、联系人、Call、credential、Webhook、禁呼和 Agent 报表执行 Tenant scope；Agent 支持 attributed/unassigned/legacy_unassigned，MySQL 用 CHECK 保证归属完整。
- 多 Gateway 使用统一非 Secret inventory，SIP 凭据只进入 FreeSWITCH；Adapter 负责健康、技术故障和恢复证据。
- reserve 固定 Trunk，授权执行完整容量/CPS 复核；明确原始 Q.850/SIP 白名单最多一次 failover，unknown 不换线，recovering 使用单探针 CAS。
- 新旧 schema 快照与一次性显式升级脚本、Agent dry-run/回填脚本、Console 团队和线路管理均已提供。

### 16.2 已通过的验证

- 全量单元测试：`402 passed`；只有改造前已有的 `test_realtime_pre_session_audio` `_observer` 失败，未混入本改造修复。
- 真实 MySQL：`19 passed`，覆盖旧库升级、旧式 INSERT 默认兼容、并发 grant/选路、全局锁、唯一 failover 子 Call、Agent 回填约束、单身份约束及启动校验。
- Console：`22` 个测试文件、`66` 项测试通过，生产构建通过。
- 独立 Docker Compose 栈使用最终镜像通过真实 HTTP 场景：创建两个 Tenant、账号创建后显式授权、Tenant 切换/停用恢复、credential 轮换撤销、相同 Robot/Task 业务 code、跨 Tenant 拒绝、Agent scoped 报表和两个健康 Gateway。
- 当前本地 `fastcall` 栈已切换到新镜像并以 `APP_ENV=test` 运行；独立验收产生的临时栈和配置已清理。

### 16.3 容量证据与未通过项

- 190 秒 10k smoke 曾通过：10,000 联系人导入 `21.65s`，授权 `191` 路，`11` 路正常收口、`180` 路保持活动，峰值活动 `180`。
- 后续按用户要求停止一小时 10k 重跑，改跑 100 个联系人、60 秒 smoke并通过：导入 `0.22s`，授权 `60` 路，保持 `60` 路 talking，扫描 `693` 次。
- **一小时正式容量门禁没有有效通过结果**：一次运行因计时/外层超时未产生最终断言，后续重跑按用户要求停止。不得把上述 smoke 写成一小时正式门禁通过，也不得据此全面开放生产 Tenant 创建。
- 真实运营商 SIP/RTP、双向媒体、运营商限速和 AI Provider 配额均为 `UNVERIFIED/NO-GO`。本地 Agent 验收镜像使用已安装依赖的 stable 基底覆盖当前源码；标准 Agent 独立构建仍受既有 `pyrnnoise==0.3.8` 分发包不可用阻塞，不作为生产镜像构建证明。

### 16.4 Codex 评审

阶段 1–5、Tenant/凭据/Agent 隔离、迁移/Docker/负载门禁及后续修复均进行了分模块只读复核。发现的归属、锁序、ID 长度、空 inventory、回填覆盖和负载断言问题均已修复并复验 PASS；最终复核未发现剩余 BLOCKER/MAJOR。


## 17. 单身份账号与 Console 交互改造（当前实现）

### 17.1 目标与不变量

本节取代早期“一个普通账号可加入多个 Tenant”的假设，面向开源项目和小公司收敛为：

1. 一个 Tenant 可以有多个账号；普通账号同一时间最多一条 active Tenant membership，在该 Tenant 内只有一个 `admin/operator/viewer` 角色。
2. Organization owner 是独立的超级管理员身份，可管理所有 Tenant、全局账号和公司 Trunk，不需要也不占用 Tenant membership，不模拟 Tenant admin。
3. 普通账号可以由 owner 显式转移 Tenant，但不得直接加入第二个 Tenant。转移只结束旧 membership 并创建新 membership，历史置为 disabled，不移动 Robot、Task、Call、credential、Webhook 或 Trunk grant。
4. 未分配账号可以存在，但不能进入业务 Console。全局账号停用与 membership 停用是两个独立事实。
5. owner 的全局账号创建、跨 Tenant 转移、Organization owner 分配、Tenant 启停和 Trunk 管理必须保持独立权限边界；Tenant admin 只能管理本 Tenant membership，且只能添加未分配的已有账号。
6. 普通账号不显示 Tenant 切换器；owner 切换 Tenant 时始终保留 owner 身份。
7. 已有 Session v3 的每请求 membership 重查继续作为授权事实源，不新增第二套角色或 Session 作废系统。跨 Tenant 转移时递增 `auth_version`，服务端拒绝全部旧 Cookie；前端收到 401 后清除本地 Cookie 并回到登录页，实现默认重新登录，不要求服务端直接删除其他设备的 Cookie。

非目标：多 Organization、普通账号多 Tenant、自定义角色、审批流、复杂组织树、跨 Tenant 搬迁 credential、owner 模拟成员、多步企业开通向导，以及对 Scheduler、Adapter、Agent 的结构性修改。

### 17.2 改造前证据与差距（历史）

- `TenantAdminUseCase.add_member` 目前只检查当前 Tenant 是否已有 membership，没有阻止同一用户加入其他 Tenant；`assign_organization_owner` 也未排除 active Tenant membership。
- `ConsoleUsersUseCase._create_user` 自己提交事务，不能与 membership 创建组成原子用例。
- `Console Session` 已按每次请求重新检查账号、Tenant 和 membership，普通账号转移后的旧 Session 可沿用该机制失效。
- `tenant_membership` 当前唯一键是 `(tenant_id, user_id)`，不能阻止同一用户在不同 Tenant 同时持有 active membership。
- `UsersPage` 仍展示和编辑旧全局 `role`；`TeamPage` 混合 Tenant、成员、credential、Trunk 和 grant，且物理容量与 grant 输入共用状态。
- 现有 `POST /users`、`POST /tenant-members`、credential、Webhook、Trunk/grant 和全部业务 scope 可以保留，不做公开 API 路径的机械重命名。
- 前一轮 1 小时负载进程在最终输出前丢失，不能记为门禁通过；本改造完成后仍需取得一次完整、可读的结果。

### 17.3 业务与代码边界

| 事实 | 所有者与修改范围 |
|---|---|
| 全局账号、密码、状态、auth_version | `console_user`；Fastcall 控制面，不新增 tenant_id 或第二份角色事实 |
| Organization owner | `organization_membership`；独立超级管理员身份，不计入 Tenant 成员数 |
| 普通账号唯一 active Tenant 与角色 | `tenant_membership`；最多一条 active，允许多条 disabled 历史 |
| Tenant 开通、账号分配与转移 | `TenantAdminUseCase`，复用同一个 `SqlAlchemyUnitOfWork` |
| 全局账号创建 | `ConsoleUsersUseCase`，增加可选的外层事务参与方式 |
| Session 与当前 Tenant | 沿用现有 Session v3，不拆分第二套 Session |
| Robot/Task/Call/credential/Webhook/grant | 保持现有 Tenant scope 和归属，不随个人账号转移 |
| Trunk/Scheduler/Adapter/Agent | 不修改运行逻辑和数据库事务 |

不新增服务、数据库、DI 容器、通用 BaseRepository、根级 packages 或平行 RBAC 模块。

### 17.4 数据模型与并发约束

`tenant_membership` 保留 `(tenant_id, user_id)` 唯一键和历史行，在 MySQL 增加 Stored Generated Column：

```sql
active_user_id = CASE WHEN status = 'active' THEN user_id ELSE NULL END
UNIQUE(active_user_id)
```

MySQL 唯一索引允许多个 NULL，因此同一用户可保留多条 disabled 历史，但最多一条 active。应用层仍必须在写入前给出明确业务错误，数据库约束负责兜底防竞态，SQLite 单元测试不能替代真实 MySQL 验证。

身份写入统一遵循：

```text
锁定 Organization
→ 锁定 console_user
→ 读取并锁定该用户的 Organization/Tenant memberships
→ 校验目标 Tenant active、账号 active、是否 owner、是否已有其他 active membership
→ 先把其他 active membership 更新为 disabled 并显式 flush
→ 目标已有 disabled 历史行时 upsert 重新启用并更新角色，否则插入新行
→ 转移时递增 console_user.auth_version
→ 写审计
→ 单次 commit
```

Organization 锁同时串行化 Tenant 启停和 owner 集合变更；现有 Tenant 启停的 Organization → Tenant 顺序保持同向。owner 分配、移除、全局账号停用、membership 添加/恢复/转移均遵守该顺序。目标 Tenant 必须在同一事务内复核 active，避免转移到正在停用的 Tenant。

规则：

- `add_member`：只接受未分配账号；已有其他 active membership 返回 `TENANT_IDENTITY_CONFLICT`，不隐式转移。
- `create_account_and_assign`：创建全局账号和唯一 active membership 必须原子提交，初始密码只在成功时返回一次。
- `transfer_membership`：仅 owner；先停用旧关系并 flush，再 upsert 目标关系，记录来源/目标/角色和 actor，同时递增 `auth_version`，全部原子提交。A→B→A 必须复用 A 的历史行，不能重复 INSERT 或删除历史。
- `assign_organization_owner`：只允许未分配账号，避免同一账号同时承担 owner 与普通 Tenant 成员两种身份。成员提升 owner 采用两个独立、显式且分别审计的操作：先移出 Tenant，再分配 owner；不提供额外的原子提升用例，无身份窗口是产品有意保留的待分配状态。
- membership 重新启用前必须重新执行单身份检查；角色变更不创建新身份。
- 数据库唯一键冲突必须映射为 `TENANT_IDENTITY_CONFLICT=409`，不能作为未处理 500。

全新 schema 与前 Tenant 一次性升级 SQL 同步该约束。现有 Tenant-aware 中间版本**必须**配套显式单身份升级脚本，并在停止全部 Console 写入和旧版本实例的维护窗口执行：先同时检查“同一用户多条 active Tenant membership”和“active owner + active Tenant member”两类冲突，存在时中止并输出 `user_id/tenant_id/role/status`，禁止静默选择；执行 DDL 后再次复检两类冲突，防止停写前残留或误操作漏入。升级后查询 MySQL metadata，确认 `active_user_id` 为 STORED GENERATED 且唯一索引 `NON_UNIQUE=0`。`CREATE TABLE IF NOT EXISTS` 不算迁移。启动 `Database.verify()` 同步校验该 Generated Column 和唯一索引，缺失时拒绝启动，避免漏跑迁移的旧库继续接受写入。

### 17.5 Application Service 修改规划

**`src/fastcall/application/console_users.py`**

- `_create_user` 增加默认 `commit=True` 参数；现有独立创建行为不变。
- `commit=False` 时只校验、添加账号和审计，由最外层用例统一提交，不在内部提交或提前返回明文失败。
- 旧 `console_user.role` 只作兼容存储，不参与 Tenant RBAC；新页面不再展示或编辑它。
- 账号列表 DTO 扩展为 `organization_role` 和可选的唯一 active membership 摘要，不返回密码哈希或历史无关数据。

**`src/fastcall/application/tenant_admin.py`**

- 提取私有的单身份校验和 membership 构造逻辑，供添加、重新启用、创建并加入、转移复用；不复制四份规则。
- 新增 `create_account_and_assign(email, display_name, role, actor)`：内部调用 `ConsoleUsersUseCase(...commit=False)` 与 `add_member(...commit=False)`，最外层一次提交。
- `add_member` 增加默认 `commit=True` 参数，并只接受未分配账号。
- 新增 `transfer_membership(user_id, target_tenant_id, role, actor)`，仅通过 owner 路由暴露；禁止隐式调用方越权。目标关系采用 upsert，旧关系先 flush 为 disabled，并同步递增用户 `auth_version`。
- 增加账号列表所需的 owner/membership 读模型，成员数只统计 Tenant membership，不包含 owner。
- `assign_organization_owner` 增加 active Tenant membership 拒绝规则；owner 被移除后一律进入未分配状态，若需再次成为普通成员则重新显式分配。

**`src/fastcall/infrastructure/tenant_repository.py`**

- 增加按用户读取/锁定 active membership、按用户列出唯一 active membership 摘要和成员计数查询；Trunk/grant 的剩余线路容量沿用线路查询，不引入成员 seat 上限。
- DAO 只负责持久化，不决定“允许加入还是转移”，不调用 Service，不提交事务。

**`src/fastcall_core`**

- `TenantScope`、Task/Contact/Call 和共享事务不变；不为单身份规则增加 core 工作流。

### 17.6 Console BFF 契约

保留现有接口，新增最小复合接口：

| 接口 | 权限 | 行为 |
|---|---|---|
| `POST /console/api/v1/tenants/{tenant_id}/accounts` | owner | 原子创建全局账号与当前 Tenant membership，返回一次初始密码 |
| `PUT /console/api/v1/users/{user_id}/tenant-membership` | owner | 分配未分配账号，或显式转移到目标 Tenant 和角色 |
| `POST /console/api/v1/tenant-members` | owner / 当前 Tenant admin | 仅添加未分配的已有账号，不隐式转移 |
| `POST /console/api/v1/organization-owners/{user_id}` | owner | 仅允许未分配账号成为 owner |

请求和响应要求：

- 创建并加入输入 `email/display_name/role`；输出 `user/member/initial_password`。
- 转移输入 `tenant_id/role`；输出当前唯一 active membership。目标 Tenant 必须在同一 Organization 且 active。
- `GET /users` 返回 `organization_role` 和 `membership: {tenant_id, code, name, role} | null`。
- `GET /tenants` 可增加 active 成员数；owner 仍可看到 disabled Tenant 以便恢复。
- 已有其他 active membership 返回 409 `TENANT_IDENTITY_CONFLICT`，不能覆盖原关系。
- 正确密码但没有 active 身份可返回 403 `NO_ACTIVE_TENANT`，供页面显示“账号尚未分配 Tenant”；密码错误仍保持统一认证失败。
- 旧 `/users/invite` 和 `/users/{user_id}/role` 暂作兼容保留，不进入当前页面；旧全局 role 不得成为越权入口。现有 `POST /users` 的 `role` 入参改为可选，省略时写固定 legacy `viewer`，新页面不再传角色。
- `api/console/auth.py` 纳入修改范围：只有密码验证成功且账号 active、但没有 active owner/Tenant 身份时才返回 `NO_ACTIVE_TENANT=403`；密码错误、账号不存在或停用仍保持统一 401。
- 增加 `GET /tenant-member-candidates`：owner 或当前 Tenant admin 可读取候选账号，仅返回全局 active、无 active owner、无 active Tenant membership 的账号，支持按邮箱/显示名过滤并限制条数，不向 admin 开放完整全局用户列表。

### 17.7 Repository、路由和错误映射

- `api/console/users.py` 增加创建并加入与转移路由，Controller 只解析参数、调用用例和返回 DTO。
- `api/console/routes.py` 保持 Tenant 创建/启停与 Session 路由，不复制身份业务逻辑。
- `api/errors.py` 增加 `TENANT_IDENTITY_CONFLICT=409`、`NO_ACTIVE_TENANT=403`；现有 `LAST_OWNER`、`LAST_ACTIVE_TENANT` 不变。
- 架构测试继续检查路由集合、UOW 组合和 Controller 不拥有事务。

### 17.8 Console 前端模块规划

沿用 React、TypeScript、现有 CSS/Select 和 `api/client.ts`，不新增 UI 框架、全局 store 或图表依赖。

**`src/fastcall/console/src/App.tsx`**

- owner 路由：`/tenants`、`/tenants/:tenantId`、`/users`、`/trunks`。
- 普通成员：`/team` 直接进入唯一 Tenant 详情，不显示其他 Tenant 切换。
- 旧 `/team` 可重定向到当前 Tenant 详情，避免旧链接失效。

**`components/AppShell.tsx`**

- 普通账号静态显示“当前 Tenant：名称”，无切换下拉。
- owner 显示 active Tenant 切换和 Organization owner 身份。
- 导航分为 Tenant 管理与 Organization 管理，不继续混用“团队与线路”。

**`features/team/`**

在现有目录内演进，避免为了命名再建平行 feature：

- `TenantListPage.tsx`：owner 创建、停用、恢复和进入 Tenant。
- `TenantDetailPage.tsx`：头部显示名称/编码/状态，页签为“成员 / API 凭据 / 线路额度”。
- `TrunksPage.tsx`：物理 Trunk、总容量、健康和只读授权摘要。
- `api.ts` 按页面拆分必要类型与请求，不创建通用 service 层。
- 原 `TeamPage.tsx` 在路由切换完成后删除，不保留两个可写页面。

关键交互：

- 创建 Tenant 后进入详情；成员为空时解释 owner 不计入成员数。
- “添加已有账号”只显示未分配账号；属于其他 Tenant 的账号引导到 owner 的账号转移页。
- “新建账号并加入”仅 owner 可见；Tenant admin 只能添加未分配账号。
- 全局账号创建只填邮箱和显示名；账号表显示 owner 标记和当前唯一 Tenant/角色。
- 转移必须明确显示来源、目标、角色和不移动业务数据；提示“转移后需要重新登录”。服务端通过 `auth_version` 拒绝旧 Cookie，前端在 401 后清理本地 Cookie 并回登录页。
- grant 固定当前 Tenant，以线路名称/前缀/剩余容量选择，不手填 Tenant ID。
- Trunk 物理容量与 Tenant grant 使用独立页面和独立字段。
- 页面显示中文业务状态，不直接暴露 active/disabled/draining 原始词。

**`features/users/`**

- 全局账号页只对 owner 可见，删除旧角色下拉和角色编辑。
- 账号表显示 Organization 权限、当前 Tenant/角色、账号状态和分配/转移操作。
- owner 的 Tenant 归属显示“不适用”，不是“未分配”。

### 17.9 分阶段实施与验收

**阶段 A：单身份约束**

- 修改 add/re-enable/owner assignment 和数据库约束，不先改页面。
- 单测：同一用户 A/B 添加被拒绝、重新启用冲突、owner 与普通成员身份互斥、普通用户无 Tenant 切换。
- 真实 MySQL：两个事务并发添加同一用户到不同 Tenant，最多一个成功；直接 INSERT 第二条 active 也被拒绝；A→B 和 A→B→A 复用历史行且始终只有一个 active。
- 增加“转移与 Tenant 停用并发”“两个 owner 并发移除”的真实 MySQL 测试，验证 Organization 锁序和最后 owner 保护是确定性业务结果，不依赖数据库死锁。

**阶段 B：原子创建与转移**

- 实现 `commit=False` 嵌套、创建并加入、显式转移和账号读模型。
- 验证创建账号成功但 membership 失败时整单回滚，不产生半账号。
- 验证转移后旧 Session 失效、新 Tenant 生效，原 Robot/Task/credential/grant 不动，审计完整；A→B→A 后最初 Cookie 仍因 `auth_version` 变化返回 401，不能复活，前端收到 401 后清除本地 Cookie 并进入登录页。
- 真实 MySQL 并发添加/转移不能产生两个 active membership，不能出现无归属但已提交的意外账号。

**阶段 C：Console 信息架构与开通流程**

- 拆分 Tenant 列表/详情、全局账号和 SIP 线路，删除旧角色编辑和手填 Tenant ID。
- 前端测试覆盖 owner/admin 可见性、成员空态、未分配、转移确认、disabled 恢复、grant 容量文案。
- `npm run build && npm test` 通过。

**阶段 D：端到端与最终门禁**

- Docker 场景：创建 Tenant A → owner 创建 admin A → 分配 Trunk/grant → 签发 credential → admin A 登录 → 尝试加入 B 被拒绝 → owner 转移 A→B → 原 Session 失效、B 正常 → A 的资源与 credential 未移动。
- 运行相关单测、真实 MySQL、全量回归和最终 Docker 镜像验收。
- 重新取得完整 1 小时 10k 控制面结果；上一丢失进程不得写成通过。
- Codex 按实际 diff 分模块复核，BLOCKER/MAJOR 修复后再收尾。

### 17.10 兼容、回滚与文档

- 新增数据库约束保留在回滚版本中；旧 Tenant-aware 代码仍可读取单身份数据。若旧代码尝试创建第二条 active membership，数据库必须拒绝而不是静默放行。
- 回滚只能回到仍执行 Tenant scope、credential 撤销和 membership 实时授权的候选版本，禁止回前 Tenant 镜像。
- 存量多 active membership 不得由迁移脚本随机保留一个；先中止并由 owner 明确处理。
- 账号转移本身可由 owner 再执行反向转移，不需要删除历史或回滚数据库。
- 同步更新本文件、`docs/SYSTEM_ARCHITECTURE.md`、`docs/modules/FASTCALL.md` 和前端说明，明确普通账号单 Tenant 单角色、owner 例外以及当前实现/待实施状态。


### 17.11 当前实施证据（2026-12-03）

- 普通账号添加、恢复、候选查询和 owner 分配均执行单身份检查；MySQL `active_user_id` 唯一索引兜底，现有 Tenant-aware 库另有强制 `fastcall_single_identity_upgrade.sql` 停写升级与启动校验。
- owner 可原子创建账号并加入、显式分配或转移；转移采用旧关系先 flush 为 disabled、目标 upsert，支持 A→B→A。角色变化与转移均递增 `auth_version` 并写审计，旧 Cookie 不复活。
- Console 已拆分 Tenant 列表/详情、全局账号和 SIP 线路；普通成员无 Tenant 切换器，owner 保留切换。全局角色编辑、disabled Tenant 进入和手填 Tenant ID 已移除，Trunk 与 grant 容量分开。
- 全量单元测试：`402 passed`，仅有改造前已有的 `test_realtime_pre_session_audio` `_observer` 失败。
- 真实 MySQL：`19 passed`，覆盖单身份并发、唯一约束、A→B→A、迁移冲突预检、可重入升级、生成表达式/唯一索引与启动校验。
- Console：`22` 个测试文件、`66` 项测试通过，生产构建通过。
- 独立最终镜像 Docker 场景通过：第二 Tenant 直接加入被拒绝，转移后旧 Session 失效，A→B→A 最初 Cookie 不复活，原 credential/grant 不移动，未分配候选受限，Tenant admin 不能创建全局账号。
- 后端、前端及补充角色路径的 Codex 实际 diff 复核均 PASS，未发现剩余 BLOCKER/MAJOR。
- 当前本地开发栈已切换到最终镜像并健康运行。真实运营商 SIP/RTP、双向媒体和 AI Provider 配额继续沿用第 16 节的 `UNVERIFIED/NO-GO`；一小时正式容量结果必须单独取得，不能以本轮账号验收替代。


### 17.12 管理界面视觉与可访问性（2026-12-03）

- Tenant 列表/详情、全局账号和 SIP 线路采用统一管理台视觉：标题与状态、轻量页签、操作卡、明确表单标签和响应式网格；空数据不再显示空表格。
- 添加已有账号、创建并加入、签发 credential、登记 Trunk 和分配 grant 均使用独立操作区；物理容量与 Tenant 额度不共用输入。
- 管理面板允许下拉层溢出，真实浏览器已展开验证未分配账号下拉无裁切；长账号名提供溢出处理。
- 创建账号与密码弹窗具备 `dialog/aria-modal`、初始输入焦点、Tab 循环、Escape 关闭和焦点恢复。
- 前端现有 `22` 个测试文件、`66` 项测试通过，生产构建通过；覆盖 owner/admin 导航矩阵、Tenant 切换后的内部路由与数据刷新、dialog 语义与焦点测试。
- 已用真实浏览器检查桌面 Tenant/SIP/全局账号页面及窄屏布局，并更新当前本地最终镜像。视觉与可访问性 Codex 复核最终 PASS，无剩余 BLOCKER/MAJOR。


## 18. Tenant 主 Token 与复制（当前实现）

- 每个 Tenant 最多一个 active 主 Token，统一使用 `kind=tenant`，同一 Token 可调用 Robot management 和外呼 OpenAPI；不再把 management/openapi 分成两套客户凭据。
- `api_credential` 同时保存认证 hash、加密密文、key version、前缀和末四位掩码。MySQL Generated Column `active_main_tenant_id` 与唯一索引防止并发产生两个 active 主 Token；创建、轮换、撤销均先锁 Tenant。
- 轮换在同一事务先撤销旧行并 flush，再插入新行。撤销后认证和复制立即失败，重新签发不再受旧撤销行影响。
- owner 和当前 Tenant admin 可通过 `POST /console/api/v1/credentials/{id}/token` 复制完整 Token，无需二次密码；operator/viewer 返回 403。创建、轮换、复制响应均为 `Cache-Control: no-store`，管理动作写审计且不记录 Token、hash 或密文。
- 新开发环境不自动导入环境 Token，也不保留 management/openapi 环境认证分支；Console 从空凭据开始，只展示主 Token 的掩码、复制、轮换、撤销或重新签发。Token 不写 localStorage。
- 现有 Tenant-aware 库使用 `deploy/mysql/fastcall_credential_upgrade.sql` 显式增加密文与唯一索引；启动校验覆盖该 Generated Column 和索引。没有密文的旧记录只能轮换，不做明文恢复。
- 验证结果：全量单元测试 `402 passed`（仅既有 `_observer` 失败），真实 MySQL `19 passed`，Console `22` 个测试文件、`66` 项测试通过；最终 Docker 镜像通过空凭据启动、双 API 访问、复制、轮换、撤销和撤销后重新签发。Codex 最终复核 PASS，无剩余 BLOCKER/MAJOR。
- 真实运营商 SIP/RTP、双向媒体、Provider 配额与一小时正式容量门禁仍为独立验收边界，不因主 Token 验收通过而改变状态。
