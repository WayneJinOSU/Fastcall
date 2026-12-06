# Console 管理列表搜索与分页改造计划

> 状态：已实施并通过验收。
>
> 本文记录本次设计、实施和验收结果；当前实现说明以 `docs/modules/FASTCALL.md` 第 13.10 节为准。
>
> 日期：2026-12-06。

## 1. 背景

Console 的任务、联系人、Call 已使用服务端搜索和稳定游标分页，但 Robot 应用、全局账号、Tenant、SIP 线路仍存在一次性读取完整列表并在浏览器中过滤或展示的情况。

随着本地应用和管理对象增多，当前方式会产生以下问题：

- 列表页一次性渲染全部卡片或表格行，页面高度和布局稳定性依赖数据量。
- 搜索只减少浏览器展示内容，不能减少数据库查询、序列化和网络传输。
- Robot 列表需要读取全部 Release 和活动 Call 聚合并逐行投影，数据量增大后成本持续上升。
- 全局账号列表会对每个账号补充 Organization 和 Tenant membership，存在明显 N+1 查询风险。
- SIP 线路若只分页 Trunk，却仍读取全部 Grant 计算已分配容量，只会转移瓶颈，不能解决完整问题。
- 如果只在浏览器中增加分页切片，会形成“看起来已分页，实际仍拉全量”的错误完成状态。

本次改造以真实服务端搜索、稳定游标分页和当前页批量投影为目标，不以增加前端页码代替后端改造。

## 2. 当前证据与基线

### 2.1 已具备的能力

- `GET /console/api/v1/outbound-tasks` 已支持 `status`、`robot_app_id`、`search`、`cursor`、`limit`。
- 联系人、任务 Call 和全局 Call 已使用游标分页。
- `fastcall/application/outbound_queries.py` 已实现筛选绑定游标、`limit + 1` 判断续页和当前页批量摘要查询。
- Console 已有通用上一页/下一页组件及 URL 查询参数恢复模式。

### 2.2 当前管理列表

| 资源 | 当前入口 | 当前排序 | 当前缺口 |
|---|---|---|---|
| Robot 应用 | `GET /console/api/v1/robot-apps` | `app_code ASC` | 全量 DAO、前端搜索与状态筛选、无分页 |
| 全局账号 | `GET /console/api/v1/users` | `created_at ASC,id ASC` | 全量读取、逐账号归属投影、无搜索和分页 |
| Tenant | `GET /console/api/v1/tenants` | owner 按 `code ASC` | 全量读取；入口同时被工作区上下文复用 |
| SIP 线路 | `GET /console/api/v1/trunks` | `code ASC` | 全量 Trunk、逐条健康和凭据投影、Grant 全量用于额度汇总 |

### 2.3 复用调用方

- 顶部 Tenant 切换器和账号分配弹窗调用无参数 `/tenants`，不能直接只收到管理页的一页数据。
- 外呼任务筛选仍需要完整的当前 Tenant Robot 选项，不能直接复用 Robot 管理页的当前页结果。
- 外部 Management API `GET /api/v1/robot-apps` 与 Console BFF 是不同消费者，本次不直接改变其默认全量契约。
- TaskCombobox 是有限结果的自动补全，不是完整管理列表，不纳入本次分页改造。

## 3. 目标、非目标与不变量

### 3.1 目标

- 在数据库查询层完成 Tenant/Organization scope、搜索、状态筛选和分页。
- 使用稳定游标，避免大 offset 和翻页期间插入数据造成重复或遗漏。
- 只投影当前页的关联数据、统计和脱敏 DTO。
- 搜索条件、筛选、游标和返回总数保持一致。
- 保持现有无参数调用的兼容性，并给消费者保留渐进迁移路径。
- 使用本地真实应用数据验证多页、搜索、筛选和布局行为。

### 3.2 非目标

- 不重写已有任务、联系人、Call 分页。
- 不引入 Elasticsearch、独立搜索服务、GraphQL、CQRS 或新基础设施。
- 不拆分 Fastcall 控制面服务或数据库。
- 不为了页码显示而引入高成本随机页跳转。
- 不在第一阶段给所有 `%keyword%` 搜索盲目增加索引。
- 不实现自动补全、报表图表或成员候选接口的通用分页框架。
- 不直接修改生产库或创建生产压测数据。

### 3.3 不变量

- 认证、角色、Tenant/Organization 数据隔离不变。
- 现有无参数 Console 请求的路径、字段和顺序不变。
- Management API 默认行为不变。
- 写操作的状态版本、审计、CSRF 和错误语义不变。
- 现有游标格式及其在途请求不因共享工具提取而改变。
- UOW 与 DAO 继续使用同一 Session；只读列表不增加隐藏提交。
- Robot 全局概览不能被当前页统计替代。

## 4. 总体方案

采用以下主链路：

```text
Console 页面
  → Controller 解析 search/status/cursor/limit
  → Application Use Case 生成规范化 filters 与 scope
  → DAO 执行 scope + filters + keyset + order + limit+1
  → DAO 单独执行筛选总数或资源概览聚合
  → Application 只批量投影当前页关联数据
  → 返回 items + total + next_cursor (+ 可选 summary)
```

核心决策：

1. **服务端过滤和 keyset 分页**，不使用浏览器全量切片。
2. **保留现有排序**，减少排序契约和游标迁移风险。
3. **新增 browse 用例/DAO 方法**，保留 legacy list 方法给现有消费者。
4. **无参数 Console 请求维持 legacy 响应**；管理页显式传递分页参数。
5. **游标绑定资源、scope、搜索和筛选**，不能跨条件或跨 Tenant 复用。
6. **先实现 Robot 闭环**，验证后再推广到 Users、Tenant、Trunks。

## 5. 通用 API 契约

### 5.1 请求参数

| 参数 | 规则 |
|---|---|
| `search` | 可选；trim 后最长 255；空字符串等价于未填写 |
| `status` 或资源专用筛选 | 可选；仅接受明确枚举，非法值返回参数错误 |
| `limit` | 可选；`1..100`；进入分页模式后使用资源默认值 |
| `cursor` | 可选；必须与当前资源、scope 和全部筛选匹配 |

分页模式由任一新查询参数触发。Console 管理页始终显式传 `limit`，不依赖隐式判断。

无参数请求继续调用原有 list 路径，返回原 `{"items": [...]}`，不强制增加新字段。

### 5.2 分页响应

```json
{
  "items": [],
  "total": 37,
  "next_cursor": "eyJmaWx0ZXJzIjp7fX0"
}
```

- `items`：当前页 DTO，字段保持原列表项契约。
- `total`：相同 scope、搜索和筛选下的总数，不是当前页长度。
- `next_cursor`：存在下一页时为字符串，否则为 `null`。
- DAO 查询 `limit + 1` 条，Application 截取前 `limit` 条生成游标。
- 不提供 `total_pages` 和任意页码游标；前端显示总数及上一页/下一页即可。

### 5.3 游标结构

沿用现有 URL-safe Base64 JSON 思路：

```json
{
  "filters": {
    "resource": "robot_apps",
    "scope": "tenant:tenant_default",
    "search": "keyword",
    "status": "enabled"
  },
  "after": ["robot-100"]
}
```

约束：

- `resource` 防止不同列表混用游标。
- `scope` 防止 Tenant 或 Organization 切换后继续使用旧游标。
- `filters` 使用 trim 和低风险规范化后的确定值，键顺序稳定。
- `after` 只包含排序键，不包含手机号、凭据或其他敏感数据。
- Base64 是编码不是加密，不将游标当作安全边界；DAO 仍强制 scope。
- 非法 Base64、JSON、缺失 filters、筛选不匹配或非法 after 均返回 `INVALID_CURSOR`。
- 提取共享 helper 时保持现有 outbound 游标序列化和错误行为不变，避免在途游标失效。

### 5.4 搜索语义

- 默认是包含匹配，AND 组合状态筛选。
- 搜索统一为大小写敏感、重音敏感：使用 `INSTR`，MySQL 显式 `utf8mb4_bin`，SQLite 使用二进制文本语义，不依赖数据库默认 collation。
- `%`、`_` 和其他通配符按普通文本处理，不开放用户自定义通配符。
- 第一阶段不做多关键词布尔表达式、拼音、模糊纠错、全文索引或跨库搜索。

## 6. 资源级设计

### 6.1 Robot 应用

#### 查询契约

```text
GET /console/api/v1/robot-apps
  ?search=keyword
  &status=all|enabled|disabled|unpublished
  &limit=12
  &cursor=...
```

- 搜索字段：`name`、`app_code`。
- 固定 scope：当前 `session.scope.tenant_id`。
- 固定排序：`app_code ASC`。
- 游标：`after = [app_code]`；`robot_app(tenant_id,app_code)` 唯一约束保证稳定。
- `enabled/disabled` 直接过滤 `robot_app.enabled`。
- `unpublished` 使用 `NOT EXISTS robot_release`，保持当前“无当前 Release”语义，不按草稿版本猜测。
- `all` 不附加状态条件。

#### 概览契约

分页响应增加 `summary`：

```json
{
  "items": [],
  "total": 36,
  "next_cursor": null,
  "summary": {
    "total": 48,
    "enabled": 35,
    "disabled": 13,
    "unpublished": 40
  }
}
```

- `total` 是当前搜索/筛选结果数。
- `summary` 是当前 Tenant 未应用搜索和状态筛选的全局概览。
- 概览使用条件聚合，不能通过完整读取应用后在 Python 中计算。
- 搜索和翻页时 `summary` 保持稳定；新建、启停、发布后重新获取。

#### 当前页投影

- Release 只查询当前页 App ID。
- 活动 Call 只按当前页 App ID 聚合。
- 不因分页重复查询全部应用的 draft 关联或运行数据。
- 原 `RobotAppsUseCase.list()` 保留给 Management API 和其他全量消费者；新增 browse 用例承载上述契约。

### 6.2 全局账号

```text
GET /console/api/v1/users
  ?search=keyword
  &status=all|active|disabled
  &limit=20
  &cursor=...
```

- 第一阶段搜索字段：`email`、`display_name`。
- 保留当前排序：`created_at ASC,id ASC`。
- 游标：`after = [created_at.isoformat(),id]`。
- `created_at` 和 `id` 均不可变，避免编辑账号后翻页位置漂移。
- 在 DAO 层完成账号分页后，再批量查询当前页账号的 Organization owner membership 和 active Tenant membership。
- Tenant 名称通过当前页 Tenant ID 批量解析，不能逐账号查询。
- 第一阶段不按 membership Tenant 名称搜索；若后续需要，应单独设计 join、去重和 owner 语义，不能悄悄扩大关键词含义。

### 6.3 Tenant

```text
GET /console/api/v1/tenants
  ?search=keyword
  &status=all|active|disabled
  &limit=20
  &cursor=...
```

- 搜索字段：`name`、`code`。
- owner：Organization 内全部 Tenant，可按状态筛选。
- 非 owner 保留当前 active membership 约束，只返回 active Tenant；管理分页入口主要用于 owner。
- 固定排序：`code ASC`，游标为 `[code]`。
- 无参数 `/tenants` 保持完整列表，继续服务顶部切换器、账号分配和既有 Session 流程。
- Tenant 管理页显式传 `limit`，不能使用无参数响应再做前端切片。
- 若未来 Tenant 数量使顶部切换器本身也需要搜索，应另立选择器契约，不在本次顺带扩大范围。

### 6.4 SIP 线路

```text
GET /console/api/v1/trunks
  ?search=keyword
  &admin_status=all|enabled|draining|disabled
  &health_state=all|healthy|unhealthy|unknown
  &limit=20
  &cursor=...
```

- 搜索字段：`display_name`、`code`、`host`、`destination_prefix`。
- 固定 Organization scope。
- 固定排序：`code ASC`，游标为 `[code]`。
- 健康筛选必须作用于实际健康状态来源，不能只过滤 ORM Trunk 后再把剩余记录标记为健康。
- 当前页健康与凭据状态批量解析，避免逐行读取。

#### Grant 额度聚合

分页 Trunk 响应增加：

```json
{
  "allocated_concurrent_calls": 3,
  "allocated_calls_per_minute": 40
}
```

- 按当前页 Trunk ID 对 Grant 做 `GROUP BY trunk_id` 聚合。
- 保留当前规则：disabled Grant 仍占用预留物理容量，不能只聚合 active。
- 无 Grant 时返回 0。
- 新字段只用于列表展示，不改变 Grant 写接口、选路或调度逻辑。
- 列表页不再为了当前页 Trunk 加载全部 Grant。
- 其他真正需要完整 Grant 的页面继续使用原接口。

## 7. 分层与事务边界

### Controller

负责：

- 认证和现有 Session 依赖。
- 查询参数、枚举和长度校验。
- 判断 legacy list 或 browse 模式。
- 返回 HTTP/JSON，不编写 SQL 或统计业务规则。

### Application Use Case

负责：

- 生成规范化 filters 和资源/scope 标识。
- 解码并验证游标。
- 调用 DAO 获取 `limit + 1`、total 和必要 summary。
- 截取当前页并生成 `next_cursor`。
- 批量获取和组装当前页 Release、活动 Call、membership、健康或 Grant 聚合。
- 不持有 FastAPI Request，不编写 ORM 查询。

### DAO/Repository

负责：

- 强制 Tenant/Organization scope。
- 搜索、状态筛选、keyset 条件、稳定排序和 `limit + 1`。
- 总数与条件聚合。
- 当前页关联数据的批量查询。
- 不做业务权限决策，不隐藏 commit/rollback。

### 事务

- 所有查询使用调用方提供的同一 UOW/Session。
- 只读 browse 不新增显式写事务或提交。
- 计数、当前页查询和批量投影使用一致的数据库会话；第一阶段不引入跨服务一致性承诺。
- 写操作刷新列表仍沿用原有写用例，不在写事务中夹带多次全量列表查询。

## 8. 前端改造设计

### 8.1 URL 与请求状态

各管理页使用 URL 保存：

```text
search、资源筛选、cursor、limit
```

- 搜索输入采用 300ms 防抖，或沿用任务页的显式查询提交；同一页只选择一种一致模式。
- 推荐 Robot 使用防抖以保留当前即时搜索体验，其他页面使用显式查询或相同组件模式。
- 每次新查询使用 `AbortController` 取消旧请求，避免慢响应覆盖新条件。
- 条件变化时删除 cursor、清空上一页栈并回到第一页。
- Tenant 切换后由现有 Session/Routes 机制重新加载，旧 scope 游标不可复用。

### 8.2 分页交互

- 上一页使用内存中的 cursor 栈，与现有任务列表一致。
- 下一页使用响应 `next_cursor`。
- 显示“第 x–y 条，共 total 条”和当前页序号。
- 不提供依赖 offset 的任意页码跳转。
- 加载期间保留面板高度和筛选控件，避免卡片网格突然跳动。
- 空结果显示搜索条件下的空态，不伪装成分页错误。
- 当当前页数据因写操作变化而变空时，允许返回上一页，并给出明确结果状态。

### 8.3 写操作后的行为

- 新建、复制、启停、额度编辑、账号状态、Tenant 状态和 Trunk 状态保持原 API 调用。
- 成功后刷新当前筛选结果与必要 summary。
- 不假设新对象一定出现在当前页；排序决定其位置。
- 操作失败保留当前页与输入，不通过跳回第一页掩盖错误。

## 9. 安全、错误与空值语义

- 所有 DAO 查询必须包含当前 scope，游标中的 scope 只是附加一致性检查。
- 不返回其他 Tenant/Organization 的存在性、总数或 summary。
- viewer/operator 的只读权限沿用原 Session 依赖，分页参数不能扩大资源范围。
- 非法筛选返回明确参数错误；非法或不匹配游标返回 `INVALID_CURSOR`。
- 搜索空字符串视为未填写；无结果返回 `items=[]`、`total=0`、`next_cursor=null`。
- 关联数据缺失时沿用现有 DTO 空值语义，不把未知 Release、健康、membership 或成本伪造成 0。
- 日志不记录完整游标中的敏感搜索内容；审计仍只记录既有写操作。

## 10. 数据库与性能策略

### 10.1 第一阶段不强制 schema 迁移

已有可利用的约束或索引：

- Robot：`robot_app(tenant_id,app_code)` 唯一键支持 scope、排序和游标。
- Tenant：`tenant(organization_id,code)` 唯一键支持 owner 列表排序和游标。
- Robot Release：`robot_release.app_id` 唯一键支持 `NOT EXISTS`。
- 其他资源先使用现有索引和主键完成正确性实现。

### 10.2 条件化索引评估

在真实 MySQL 8.4 上使用代表数据量和 `EXPLAIN` 评估：

- Users 的 `(created_at,id)` 排序与游标。
- 带状态筛选的 Tenant/Trunk 排序。
- 当前页 Grant 聚合的 `trunk_id` 索引。
- 高频搜索的扫描行数和响应时间。

只有证据表明需要时才增加独立 upgrade SQL，并同步 current schema 和启动检查。`%keyword%` 包含搜索通常不能利用普通 B-tree 前缀索引，不以“加索引”作为文本搜索的万能承诺。

### 10.3 查询预算

每个分页请求应保持有界：

- 1 条当前页查询。
- 1 条筛选 total 查询。
- Robot 可额外包含 1 条 summary 聚合、1 条当前页 Release、1 条活动 Call 聚合。
- Users 的归属投影使用固定数量批量查询，不随页内账号数增长。
- Trunks 的健康、凭据和 Grant 投影使用固定数量批量查询。

## 11. 本地压测数据设计

### 11.1 数据规模

第一批创建 36 个 Robot 应用：

- 名称：`[UI压测] Robot 001` 至 `[UI压测] Robot 036`。
- Code：`ui-loadtest-robot-001` 至 `ui-loadtest-robot-036`。
- 24 个 enabled、12 个 disabled。
- 全部 unpublished，不创建 Task、Call、Release 或真实外呼。
- 只写入本地 Default Tenant。

36 个新增应用叠加存量数据，足以验证至少三页卡片、搜索、状态筛选和翻页布局。

### 11.2 创建方式

- 通过现有 Management API 创建，保留应用校验、唯一约束和审计。
- 在容器内部使用已有管理凭据，不打印、不复制、不提交 token。
- 创建脚本幂等：按稳定 Code 检查并跳过已存在对象。
- 启停通过现有 API 完成，不直接修改 ORM 布尔值。
- 不直接拼 SQL INSERT 绕过应用规则。

### 11.3 清理前提

当前没有通用删除 App 的 UI/API。执行压测前必须先准备并评审本地专用清理方案：

- 只匹配 `ui-loadtest-%`。
- 删除前确认没有 Task、Release、Version、Call 或其他业务引用。
- 记录将删除的 App ID 和数量，不输出凭据。
- 使用明确事务处理应用及关联审计，失败整体回滚。
- 清理脚本不进入生产部署，不扩展为通用业务删除能力。

未准备清理方案前，不执行批量写入。

## 12. 分阶段迁移与回退

### 阶段 0：测试与契约基线

工作：

- 记录相关 API 响应、排序、调用方和当前工作区修改。
- 运行 Fastcall 目标单测、Console 目标测试与构建。
- 确认本地 MySQL 数据量和现有索引。

验收：

- 基线可复现；既有失败单独记录。
- 外部 Management API 与 Console 无参数响应样例已保存。

回退：未修改实现。

### 阶段 1：共享游标与 Robot 服务端闭环

工作：

- 提取或复用游标 helper，保持 outbound 格式不变。
- 新增 Robot browse DAO/Use Case、搜索、筛选、total、summary。
- Console `/robot-apps` 增加可选分页参数；无参数保持 legacy。
- 前端接入 URL、取消请求、游标栈和分页 UI。

验收：

- 多页无重复、无遗漏。
- 搜索与状态均在 SQL 层生效。
- summary 不受页码和搜索影响。
- Management API 与无参数 Console 契约测试通过。

回退：

- 前端可切回无参数 legacy list。
- 新 browse 路径独立回退，不影响已有 list 和写操作。

### 阶段 2：本地 36 应用压测

工作：

- 先验证清理脚本的匹配范围与回滚。
- 创建并启用/停用压测应用。
- 在真实本地容器执行搜索、筛选、分页和布局验收。

验收：

- 创建数量准确，重复执行不增加重复数据。
- 至少三页无布局崩坏，无全量卡片一次性渲染。
- 无真实外呼和供应商副作用。
- 验收后按确认结果保留或清理压测数据。

回退：使用已验证的本地专用清理事务。

### 阶段 3：Users 与 Tenant 推广

工作：

- Users 保留 `created_at,id` 游标，批量投影当前页归属。
- Tenant 保留无参数上下文接口，管理页使用显式分页。
- 增加搜索、状态筛选、URL 和分页测试。

验收：

- 顶部 Tenant 切换器与账号分配仍获得完整必要数据。
- Users 投影查询数不随数据总量增长。
- owner/非 owner scope 和状态约束不扩大。

回退：各资源独立使用 legacy list，不影响 Robot 已验证闭环。

### 阶段 4：Trunks 与 Grant 聚合

工作：

- Trunk 搜索、状态筛选和游标。
- 当前页健康、凭据与 Grant 聚合。
- 列表切换到响应中的 allocated 字段。

验收：

- disabled Grant 仍占容量，数值与旧列表一致。
- 不再为当前页线路读取全部 Grant。
- 排空、停用、编辑和发布行为不变。

回退：恢复旧列表投影和 `/grants` 读取；新 allocated 字段为扩展，不破坏旧客户端。

### 阶段 5：性能复核与文档收敛

工作：

- 真实 MySQL EXPLAIN 和查询计数。
- 只有性能证据需要时提交独立索引迁移。
- 更新 `docs/modules/FASTCALL.md` 与前端技术规范。
- 收敛本计划，区分已实现和未实施项。

验收：完整验证门禁通过，Codex 实际 diff 审查无剩余 BLOCKER/MAJOR。

## 13. 测试与验收矩阵

### 13.1 后端单元与集成

- 各资源第一页、中间页、最后一页和空页。
- 相同排序键时以 ID 或唯一 Code 保证稳定顺序。
- 翻页期间新增对象不造成当前游标重复或遗漏。
- 搜索 trim、空字符串、通配符转义和大小写行为。
- 所有状态枚举及非法状态。
- 非法 Base64、非法 JSON、资源不匹配、scope 不匹配、filters 不匹配和非法 after。
- Tenant/Organization 隔离和跨 scope total/summary 隔离。
- 无参数 legacy 响应、字段和顺序不变。
- Management API 默认契约不变。
- Users 当前页归属批量投影和缺失归属空值。
- Robot unpublished、Release 与活动 Call 只处理当前页。
- Trunk disabled Grant 额度仍被统计，空 Grant 返回 0。
- 所有 browse 查询不提交事务、不改变状态版本。

### 13.2 前端

- 搜索防抖或提交行为、请求取消和慢响应乱序。
- 条件变化清空 cursor 和上一页栈。
- 刷新后从 URL 恢复搜索、筛选和当前游标。
- 上一页/下一页、total 和空态。
- Robot 全局 summary 与筛选 total 独立。
- 写操作后刷新当前页，不破坏筛选。
- 桌面、窄屏和手机下搜索、卡片/表格和分页不溢出。

### 13.3 真实本地库与容器

- 36 个压测应用准确创建，幂等重复执行。
- 多页无重复 ID，搜索结果数与数据库一致。
- 页面不再一次性渲染全部应用卡片。
- 典型查询执行计划和查询计数符合有界设计。
- `fastcall-api` 重建后 healthy，旧管理接口冒烟通过。
- 无 SIP 注册、配置发布、 originate 或外部通知副作用。

### 13.4 标准命令

实施后至少运行：

```bash
venv/bin/python -m pytest tests/unit/fastcall tests/unit/architecture
cd src/fastcall/console && npx vitest run && npm run build
```

按实际修改补充 MySQL 集成测试和静态依赖检查。不得只以 import、容器启动或单页截图宣称完成。

## 14. 风险、兼容与回滚

| 风险 | 影响 | 控制方式 |
|---|---|---|
| 只实现前端分页 | 后端与网络仍全量 | 以 SQL 条件、查询计数和响应契约为验收证据 |
| 默认响应直接分页 | 顶部 Tenant、任务筛选、外部客户端缺数据 | 无参数 legacy 保留，管理页显式 opt-in |
| 排序键可变 | 编辑后翻页重复或遗漏 | 使用 Code 或 created_at+id 等不可变键 |
| 游标跨条件复用 | 错误结果或跨 Tenant 混淆 | resource/scope/filters 绑定并严格报错 |
| Robot summary 变成当前页统计 | 业务数字误导 | 独立全局条件聚合与前端测试 |
| Users N+1 未解决 | 数据量大仍慢 | 当前页批量 membership/Tenant 投影 |
| Trunk 分页但 Grant 全量 | 瓶颈转移 | 当前页 Trunk ID 聚合 Grant |
| 盲目添加索引 | 迁移成本但搜索仍全扫描 | 真实 MySQL EXPLAIN 后独立迁移 |
| 压测数据无法清理 | 本地库污染 | 写入前准备限定前缀、无引用校验和事务清理 |
| 共享 helper 改变旧游标 | 在途任务/Call 翻页失效 | 保持 outbound 序列化兼容并补契约测试 |

代码回退以资源为独立切片。压测数据不能依靠 Git 回退，必须使用已验证的数据清理事务。索引若后续增加，优先采用可扩展、可回退的独立迁移。

## 15. 建议修改范围

正式实施时预计涉及：

- `src/fastcall/api/console/routes.py`：Robot 与 Tenant 查询参数。
- `src/fastcall/api/console/users.py`：账号 browse 入口。
- `src/fastcall/api/console/trunks.py`：线路 browse 入口。
- `src/fastcall/application/robot_apps.py`：Robot browse 用例，保留 legacy list。
- `src/fastcall/application/console_users.py`：当前页账号批量归属投影。
- `src/fastcall/application/trunk_admin.py`：当前页线路和额度投影。
- `src/fastcall/infrastructure/`：各资源 DAO 查询和聚合。
- `src/fastcall/application/outbound_queries.py`：仅在保持契约的前提下复用共享游标 helper。
- `src/fastcall/console/src/features/apps/`：Robot 搜索、筛选和分页。
- `src/fastcall/console/src/features/users/`：账号搜索与分页。
- `src/fastcall/console/src/features/team/`：Tenant 和 Trunk 搜索与分页。
- `tests/unit/fastcall/` 与 Console 对应测试。

不修改 Adapter、FreeSWITCH、Agent、Scheduler 拨号逻辑或外呼状态机。

## 16. 已确认决策与待评审项

### 已确认建议

- 必须做服务端搜索和游标分页，不能只增加前端页码。
- Robot 第一阶段每页 12，表格管理资源默认每页 20。
- 保留现有排序和无参数 legacy 调用。
- Robot 概览独立聚合。
- Users 保留 `created_at,id` 顺序。
- Tenant 上下文调用与管理分页调用需要区分。
- Trunk 必须同时解决当前页 Grant 聚合。
- 先做 Robot 和 36 个本地压测应用，再逐步推广。

### 实施决策

- 四类管理列表均采用 300ms 防抖，搜索词与 URL 的 search 参数独立同步，切换筛选不会丢失待提交关键词。
- 本地 36 个压测应用验收后保留，名称和 Code 均带明确压测标识。
- Users 第一阶段只搜索账号邮箱和显示名，不扩展为 membership Tenant 名称搜索。
- Trunk 第一阶段已包含搜索、管理状态和健康状态筛选。
- legacy 全量接口本次保留，不制定隐式废弃或强制切换。

## 17. 完成定义

只有同时满足以下条件才可宣告完成：

- 目标资源在数据库层完成 scope、搜索、筛选和游标分页。
- 关联投影和统计有界，不把全量瓶颈转移到 Release、membership 或 Grant。
- 无参数兼容路径、权限、写操作和现有任务/Call 分页无回归。
- 36 个本地应用压测通过，且数据保留或清理状态明确。
- 前后端测试、生产构建、真实容器和必要 MySQL 验证通过。
- Codex 审查实际 diff，BLOCKER/MAJOR 全部修复。
- 正式模块文档更新，规划与当前实现不再混淆。

最终状态：已完成实施、回归、真实本地容器验收和独立复核。

## 18. 实施与验收结果

### 18.1 已实施

- Robot、Users、Tenant、Trunks 的服务端搜索、筛选、稳定游标分页、total 和 legacy 无参数兼容路径。
- Robot 全局 summary、当前页 Release/活动 Call 批量投影。
- Users 当前页 Organization/Tenant membership 与 Tenant 名称批量投影。
- Trunks 当前页健康、凭据、Grant 聚合及 allocated 字段，列表不再读取全量 Grant。
- 前端 300ms 防抖、URL 状态、AbortController、上一页游标栈、分页范围与页序号、写后刷新和筛选空态。
- 搜索采用大小写敏感、重音敏感的 `INSTR`；MySQL 显式 `utf8mb4_bin`，SQLite 使用二进制文本语义。
- 无数据库字段或索引迁移。真实 MySQL `EXPLAIN` 显示 Robot 游标查询使用 `uq_robot_app_tenant_code`。

### 18.2 本地压测数据

- 已通过 `RobotAppsUseCase` 在本地 Default Tenant 创建 36 个应用，保留唯一性校验、审计和事务。
- 24 个 enabled、12 个 disabled、36 个 unpublished，业务引用为 0。
- 幂等复跑结果为 `Created: 0`。
- 当前本地 Robot 总数为 39；36 个 `[UI压测]` 应用按用户要求保留，未执行清理。
- 未创建 Task、Release、Call，未触发 SIP 注册、配置发布或外呼。

### 18.3 验证

- `tests/unit/fastcall` + `tests/unit/architecture`：191 项通过。
- Console：26 个测试文件、92 项测试通过；TypeScript 与 Vite 生产构建通过。
- 真实本地 MySQL：36 个压测应用正好三页、Code 无重复且有序；enabled=24、disabled=12、精确搜索正确。
- 无参数 legacy 返回完整 39 个应用且不包含分页 total；Users、Tenant、Trunks browse 响应通过。
- 严格 Base64、缺失 after、空状态枚举、大小写搜索在真实容器复验通过。
- `fastcall-api` 镜像重建并更新，健康检查为 `healthy`。
- `git diff --check` 通过。

### 18.4 独立审查

- Codex 初审无 BLOCKER，报告 3 个 MAJOR、5 个 MINOR。
- 已修复：严格游标 Base64/after、筛选期间旧游标、跨库搜索语义、空枚举、防抖与筛选竞态、分页范围页码、Tenant 写错误反馈和 Trunk 筛选空态。
- 已为上述边界补充后端复现测试和前端行为测试。
- Codex 最终针对性复核结果为 **PASS**，上述 8 项均未发现仍可复现的 BLOCKER/MAJOR/MINOR；复核基于当前代码、测试断言及已完成的 191/92 项回归和真实 MySQL 验收结果。

### 18.5 已知限制

- 无参数 legacy 列表仍保留全量行为，供既有消费者使用；后续是否废弃需单独评估。
- 不提供任意页码跳转，使用上一页/下一页和游标栈。
- 搜索为大小写、重音敏感，不包含全文检索、拼音或模糊纠错。
- 本次只做本地部署与验证，未进行生产部署或生产规模压测。
