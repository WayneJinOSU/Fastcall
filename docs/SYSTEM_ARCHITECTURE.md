# Fast-Call 系统架构总览

本文是当前系统的总入口，说明设计目标、模块边界、接口协作、内部事务和运行约束。模块内部细节见各分册。

## 1. 系统目标与范围

系统提供完整的自动外呼闭环：

```text
创建任务 → 加密导入联系人 → 调度与预留 → Adapter 拨号
→ Agent 语音对话 → 电话终态与重试 → 查询/API → Webhook 通知
```

核心目标：

- 外呼任务、联系人、Call、事件和结果可恢复、可追溯。
- 同一 Call 最多授权一次 originate，重启和恢复不得补发含义不明的拨号。
- 终态、重试额度、任务完成和对应 Outbox 在明确事务中处理。
- Agent 语音业务与外呼任务控制解耦，双方通过稳定协议协作。
- 本地减少控制面进程数，生产保留独立故障和部署边界。
- 默认只要求客户处理 `contact.completed`、`task.completed`、`task.cancelled`。
- 单 Organization 下支持多 Tenant 隔离；普通账号同一时间只属于一个 Tenant 并只有一个角色，Organization owner 可跨 Tenant 并显式转移账号。Tenant-bound credential、公司级 Trunk 与 Tenant grant 保持独立。
- 自动选路按目的地、授权、健康、容量和速率固定 Trunk；明确技术故障最多切换一次，并支持熔断与有界恢复探测。

当前不包含多 Organization 创建、预测式外呼、多活 Scheduler、多 Adapter ownership、人工坐席扩容或新的消息基础设施。内部结果修订和 Admin review 代码保留，但当前正常客户流程不依赖人工处理。

## 2. 架构边界

系统有三个运行服务和一个共享库：

| 名称 | 类型 | 职责 |
|---|---|---|
| `fastcall` | 控制面服务 | Robot Config、Open/Admin API、任务、调度、查询、Webhook |
| `fastcall_adapter` | 电话运行面服务 | 拨号授权、单次 originate、ESL、媒体、Session、核查、挂断 |
| `collection_agents` | AI 语音服务 | Bot Pipeline、STT/LLM/TTS、语音信箱、通话记录和分析 |
| `fastcall_core` | 共享 Python 库 | 外呼领域、共享事务用例、ORM/DAO/UOW；不独立运行 |

关键理解：Fast-Call 和 Adapter 是同一外呼业务边界内的两个部署单元，不是完全独立的数据域。二者共享 core 和 MySQL 事务语义；Collection Agent 是独立业务边界，不依赖 Fast-Call 内部 Python 包。

依赖方向：

```text
fastcall ───────────┐
                    ├──> fastcall_core
fastcall_adapter ───┘

collection_agents 不依赖上述三个包
```

## 3. 当前代码地图

```text
src/
├── fastcall/
│   ├── api/                    # openapi、adminapi、console、management、health
│   ├── application/            # 任务、调度、查询、Webhook、Robot 用例
│   ├── domain/                 # Robot Config 与输入校验规则
│   ├── infrastructure/         # 控制面 DAO、HTTP clients、UOW、Webhook 安全
│   ├── main.py                 # FastAPI 应用工厂与组合根
│   ├── local_main.py           # 本地 API + Scheduler + Webhook Worker
│   ├── scheduler_main.py
│   └── webhook_main.py
├── fastcall_adapter/
│   ├── api/                    # 独立 app、依赖、Schema、错误与路由
│   ├── application/            # dispatch、media、checks、hangup、telephony
│   ├── infrastructure/         # Adapter DAO/UOW、ESL Gateway、DB/crypto
│   ├── settings.py
│   └── main.py
├── fastcall_core/
│   ├── domain/                 # Task/Contact/Call、状态、重试、时间窗、结果码
│   ├── application/            # 终态、Session、分析、版本读取、共享视图
│   └── infrastructure/         # ORM、共享 DAO、core UOW、DB/crypto
└── collection_agents/
    ├── bots/                   # standard、realtime、copilot
    ├── processors/             # 通用与模式处理器
    ├── handlers/               # 业务动作
    ├── services/               # Provider、语音信箱和音频资源
    ├── transport/              # WebSocket 协议
    ├── storage/                # Agent 自有落库
    └── server/                 # FastAPI 应用与生命周期
```

根目录继续使用统一的 `tests/`、`deploy/`、`requirements.txt`、`pyproject.toml` 和 `venv`。`assets/`、`templates/`、`data/` 仍属于 Agent 的现有资源和运行数据布局。

## 4. 运行单元与端口

| 运行单元 | 本地开发 | 生产 |
|---|---|---|
| Fast-Call 控制面 | `fastcall.local_main`，默认 8770 | API、Scheduler、Webhook 独立入口 |
| Adapter | `fastcall_adapter.main`，默认 8767 | 独立单副本、单 worker |
| Collection Agent | `main.py`，默认 8765；可按环境使用其他端口 | 独立单副本 |
| FreeSWITCH | Docker，ESL 默认 8021 | 外部电话基础设施 |
| MySQL | 本地或独立实例 | 业务事实源 |
| 测试 Webhook 接收端 | 验收时临时 HTTPS 服务 | 不属于业务服务 |

生产 Scheduler、Adapter、Webhook 和 Agent 使用单副本 `Recreate`，禁止滚动期间新旧实例并存及 HPA。本地聚合入口不得与独立 Scheduler/Webhook Worker 双跑。

## 5. 接口协作总表

| 调用方 → 接收方 | 接口 | 用途与约束 |
|---|---|---|
| 客户 → Fast-Call | `/openapi/v1/...` | 任务创建、名单、控制、查询；Bearer 认证 |
| 管理端 → Fast-Call | `/adminapi/v1/...` | 查询、delivery reset、review 兼容代理 |
| Fast-Call Scheduler → Adapter | `POST /internal/v1/calls/{call_id}/dispatch` | 提交预留 Call；Adapter token，不授予 Scheduler ESL 权限 |
| Fast-Call → Adapter | `POST /internal/v1/calls/{call_id}/hangup` | 取消后的即时幂等挂断快路径 |
| Fast-Call → Adapter | `POST /adminapi/v1/calls/{call_id}/review` | 固定上游的认证代理，转发 actor，不由控制面操作 DB |
| Adapter → FreeSWITCH | ESL | originate、事件、通道恢复、媒体和挂断 |
| FreeSWITCH → Adapter | `/internal/media/{call_id}` WebSocket | PCM16LE、单声道、8kHz 媒体流 |
| Adapter → Agent | `/ws-v2` WebSocket | start、Session 生命周期、音频和控制事件 |
| Agent → Adapter | `session.attached/ready/failed/completed` | 代际、ACK 与幂等事件；当前 completed 主要携带 voicemail，完整分析仍由 Agent 独立落库 |
| Fast-Call → 客户 | HTTPS Webhook | 稳定 event ID、HMAC-SHA256、重试与地址安全校验 |
| Agent → STT/LLM/TTS | Provider SDK/API | 真实语音交互，不经过 Fast-Call 数据模型 |

详细路径和字段见本总览的数据、接口与状态章节以及各模块分册。

## 6. 主流程

### 6.1 创建与拨号

1. Open API 创建任务并导入加密联系人；控制台 `/tasks/new` 向导也支持创建（CSV/XLSX 导入、全文件预检、创建与导入单事务）。
2. 启动时固定 Robot 精确版本和配置哈希。
3. Scheduler 选择到期联系人，在 Tenant 获授权的线路池内检查目的地、窗口、共享/专属禁呼、健康、容量和速率，创建固定 `trunk_id` 的 `reserved` Call。
4. Scheduler 通过内部 API 请求 Adapter dispatch；Adapter 只能使用该 Call 已固定的 Trunk，不重新搜索线路。
5. Adapter 在同一事务中再次校验归属、状态、Trunk/grant、健康、容量、禁呼和拨号授权，提交 `dial_requested_at` 后才发送一次 originate。
6. 授权前确定失败可释放并由 Scheduler 重选；授权后结果未知或重启时不自动重发，进入核查或按确定事实恢复。
7. 只有结构化原始 Q.850/SIP 白名单证明的明确技术故障才进入一次 `PENDING_FAILOVER`，由 Scheduler 创建唯一子 Call；第二跳不递归，unknown 不换线。

调度器每轮额外执行兜底：完成扫描（无未完成联系人即 completed）、deadline drain+grace（到期停新拨，超过 600s 宽限强制取消）、在途看门狗（按阶段超时，先写版本化挂断指令，超过 grace 仍无终态才强制 `WATCHDOG_TIMEOUT`；Adapter 对看门狗指令做状态栅栏核对，状态已推进则丢弃）。

### 6.2 Agent Session 与语音

1. FreeSWITCH 接听后，Adapter 建立 Agent Session 并启动媒体。
2. Agent 按 `(call_id, claim_generation)` attach，attached 持久化并 ACK 后才初始化 Pipeline。
3. ready 持久化并 ACK 后，Adapter 发送 answer 和预缓冲音频。
4. 媒体按 320B/20ms 帧传输，双方队列最多 500ms；FreeSWITCH→Agent 队列溢出时丢最旧帧，Agent 输出队列溢出时终止当前 Call。
5. Agent 的语音信箱、分析和落库独立执行；Fast-Call 可用 FreeSWITCH 技术终态完成闭环。

### 6.3 终态与通知

1. 电话事件去重并关联正确的主通道。
2. core 的终态用例更新 Call、Contact、重试、任务完成和 Outbox。
3. Webhook Worker 独立领取和投递，不影响电话状态。
4. 默认关闭 `contact.result_changed` 的生成与投递；内部 revision 和 API 查询仍保留。
5. 显式开启后，人工或迟到事件修订使用原稳定事件契约。
6. `unknown` 会保留 Contact 的活动 Call 关系并继续占用容量；任务可以先 completed，但容量需要后续核查/review 或可靠终态释放，不能把 unknown 当作无成本终态。

### 6.4 取消与挂断

1. 控制面在一个事务中取消任务、处理 pending Contact 并写任务/联系人 Outbox。
2. 未授权 `reserved` Call 直接终态化为 cancelled，不生成无效挂断指令。
3. 需要挂断的活动 Call 写入专用 `call.hangup_requested`，`hangup_active=false` 不写。
4. 提交后即时通知 Adapter；通知使用有界并发和总超时，失败不改变已提交取消事实。
5. Adapter 周期对账通过租约恢复指令，幂等挂断，只有确认终态后才将指令标记 processed。
6. 普通 EventWorker 不领取挂断指令。

## 7. 数据、事务与内部设计规则

- MySQL 是任务、联系人、Call、事件和 Outbox 的事实源。
- Task、Contact、Call 使用 `state_version` 和条件更新；Call 操作校验 `contact.active_call_id`。
- `result_revision` 用于结果和通知版本，与内部状态版本分离。
- 每种 UOW 及其 DAO 共享同一个 SQLAlchemy Session。
- 最外层 Service/Worker 拥有 commit/rollback；Controller 和 DAO 不拥有事务。
- 嵌套 Service 使用 `commit=False`，不得把多表终态拆成多次提交。
- Worker 的租约领取与处理结果保持独立事务语义。
- core 不读环境变量、不包含 FastAPI/ESL/Scheduler/Webhook 工作流。
- 新增共享代码必须证明双方真实复用，不为假想需求建立通用框架。

Fast-Call 当前结构由 `deploy/mysql/fastcall_current_schema.sql` 唯一描述，不再维护 Alembic 基线或版本表。Fast-Call 的 `outbound_call_analysis` 与 Agent 旧 `call_analysis` 物理分离，不改旧表结构。

## 8. 安全约束

- Open API、Admin、Adapter、Agent 和媒体使用不同凭据；每个 Tenant 最多一个 active 主 Token，同时覆盖 Robot management 与外呼 OpenAPI。Token 哈希用于认证，密文用于 owner/admin 复制，轮换和撤销即时生效。
- Console Session v3 绑定 active Tenant，并在每次请求重查 Organization/Tenant membership；账号创建与成员授权是两个独立操作。
- Agent 报表列表、聚合、facet 和记录详情都带 Organization/Tenant/attribution scope；未归属记录只进入 owner 专用核查。
- 号码和变量使用带版本认证加密，去重和禁呼使用 keyed HMAC；禁呼支持 Organization 共享与 Tenant 专属。
- Webhook 仅 HTTPS；重新解析并校验全部 IP，连接已验证地址，同时保留 Host/SNI/证书校验。
- 禁止重定向和环境代理；私网仅按 hostname/CIDR 白名单开放，链路本地与云元数据地址始终拒绝。
- 重试保持 event ID 和 payload 不变。
- 日志、Webhook 和文档不得新增完整号码、敏感变量、完整对话、录音或密钥。
- 根 `.dockerignore` 排除 `.env*`、运行数据、虚拟环境和 Git 元数据；服务镜像使用选择性 COPY。

## 9. 验证与当前证据

2026-12-03 的 Tenant/Trunk 改造完成目标测试、真实 MySQL、Console 和独立 Docker 双 Tenant 验收，详细结果及容量限制见 [实施与验收记录](TENANT_TRUNK_IMPLEMENTATION.md#16-实施与验收记录2026-12-03)。一小时正式容量门禁没有有效通过结果，真实运营商 SIP/RTP 和 Provider 配额仍为 NO-GO/UNVERIFIED。

以下为 2026-11-19 的历史验证记录：

- Mock Call 运行功能、Console 页面、loopback 媒体和 direct-playback 补丁已移除；历史 `origin=mock_call` 数据、来源过滤和存量字段保留。旧 Mock 验证不再代表当前可用的测试入口。
- 本次生产 FreeSWITCH 改造后的目标测试 58 项通过，Adapter 61 项、Fast-Call 79 项通过；全量单元测试 301 项通过，既有 Realtime `_observer` 失败 1 项，与基线相同。Compose 配置结构校验、Shell 语法、smoke 内嵌 Python 编译和 `git diff --check` 通过。
- ARM64 官方包镜像已构建并通过完整镜像 smoke：`fastcall-freeswitch@sha256:19b9c320d1e53e32a807fb352893227d790b96d0d65bceb18a738103b03ba320`，`mod_audio_stream.so` SHA-256 为 `d45befedb9369147daecf9a4e27bab923402bbb1a54213f13def34bf872e8f28`。已验证模块实际加载、包 ABI、目录权限、生产负向门禁、WSS/TLS、SIP REGISTER 摘要认证和错误密码拒绝。Docker Hub 直连曾超时，实际构建使用相同 digest 的镜像代理。真实运营商 SIP/RTP 与 AI 媒体仍为 `UNVERIFIED`；历史 Console、普通 outbound 集成和浏览器验收不替代真实线路验证。
- 真实 SIP App/WSS 曾复现上行转写正常但完全无声且没有 `chunk_played`；源码确认 `park()` 默认只读上行，模块需要可替换的下行写帧。originate 增加原生 `send_silence_when_idle=-1` 后，保留官方 1.11.4 和未修改模块即可持续提供静音写帧。复验已观察到 `chunk_played` 和多轮有效对话，最终以 `USER_HANGUP` 完成、任务 `completed`、通道清零，内部 SIP App 双向 AI 链路通过。真实运营商 SIP/RTP 仍未执行，生产保持 NO-GO。
- 新增火山 ASR/TTS WebSocket 适配器及能力目录，覆盖连续音频、最终/中间转写、多 Session 复用、取消和清理；全量测试相应增加。Agent 镜像构建目前被既有 `pyrnnoise==0.3.8` 分发包不可用问题阻塞，火山真实凭据、国内连通性和延迟尚未验收。
- 真实浏览器已验收登录、任务列表/详情、联系人、Call、通话技术分析，以及任务启动、暂停、恢复和取消；Agent 不可用恢复、BI 和日历页面已有历史验收。
- Agent 的 attached 等待 ACK 断线已纳入 slot `try/finally` 释放，并有目标回归。
- 历史 SIP/App、loopback 和 Mock 结果只作为当时链路的证据，不替代当前真实运营商 SIP INVITE/RTP、NAT、双向媒体或 Adapter/Agent 全链路验收。
- 真实 MySQL 集成在缺少独立测试库时不得记为已执行；镜像入口加载、容器启动和健康检查不能替代真实业务链路。

## 10. 后续修改入口

- 修改 Open/Admin API、Scheduler、Webhook：阅读 [Fast-Call 控制面](modules/FASTCALL.md)。
- 修改拨号、ESL、媒体、核查、挂断：阅读 [Adapter](modules/FASTCALL_ADAPTER.md)。
- 修改状态机、终态、共享 DAO/UOW：阅读 [Core](modules/FASTCALL_CORE.md)。
- 修改 Bot、Provider、语音信箱、Agent 协议或落库：阅读 [Collection Agent](modules/COLLECTION_AGENT.md)。

任何跨模块修改都需要先确认接口、事务和部署约束，再更新对应文档与测试。

## 11. 数据所有权速查

| 数据域 | 所有者 | 核心内容 |
|---|---|---|
| Tenant 与授权 | `fastcall` | Organization、Tenant、membership、Session v3、Tenant-bound credential |
| 线路与授权额度 | `fastcall` / `fastcall_adapter` | 控制面拥有 Trunk/grant；Adapter 独占健康观测，Call 固定 reserve 选路事实 |
| Robot Config | `fastcall` | 按 Tenant 隔离的应用、草稿、不可变版本、Release、审计、能力目录 |
| Outbound 任务 | `fastcall` 与 `fastcall_core` | 任务配置、时区窗口、重试策略、客户标识、结果版本 |
| 联系人与名单 | `fastcall_core` | 加密号码/变量、HMAC、重试、活动 Call、最终结果 |
| 电话与通道 | `fastcall_adapter` 与 `fastcall_core` | 授权、FreeSWITCH UUID、Session、核查、挂断和原始事实 |
| 事件与 Outbox | `fastcall_core` | 稳定事件 ID、payload/hash、事务 Outbox、处理租约 |
| Webhook 投递 | `fastcall` | HTTPS/HMAC 安全投递、地址快照、重试和 delivered/failed 状态 |
| Agent 通话与分析 | `collection_agents` | call_record、call_transcript、call_analysis、Provider 指标 |
| 业务分析 | `fastcall_core` | `outbound_call_analysis.business_result`，不改变电话技术结果 |

Fast-Call 与 Agent 分别使用 `deploy/mysql/fastcall_current_schema.sql` 和 `agent_current_schema.sql` 描述当前结构，不共享版本表或自动迁移。前 Tenant 旧库分别使用 `fastcall_tenant_upgrade.sql`、`agent_tenant_upgrade.sql` 显式升级；Agent 历史归属再由 `scripts/backfill_agent_tenancy.py` 按可靠 Call 关系回填，不能默认归入某个 Tenant。`outbound_call_analysis` 不覆盖 Agent 旧 `call_analysis`。

## 12. 基础设施与运维约束

- FreeSWITCH 负责 SIP 注册、拨号、接听、挂机、CDR 和电话音频。统一镜像由 `deploy/freeswitch/Dockerfile` 构建，加载 Sofia 和 `mod_audio_stream`；Mock loopback 与 direct-playback 补丁已移除。`APP_ENV=prod` 的 originate 始终使用 `sofia/gateway/{gateway}/{callee}`，不查询或回退到 SIP App 注册路由；非生产保留显式 user/默认测试路由。
- 镜像使用 Debian 12 和 SignalWire 官方预编译 FreeSWITCH/Sofia 包，不再从源码编译 PCRE、spandsp、Sofia 或 FreeSWITCH 核心。基础镜像 digest、FreeSWITCH 发布版本 `1.11.4-release-44405182291-795228ad43` 和未打补丁的 `mod-audio-stream` commit `a25fb1fe530ec6a612d321ff04f70be69b1a257c` 固定；构建按当前 amd64/arm64 架构解析该发布版本的唯一官方包并校验架构，也可用 `FREESWITCH_PACKAGE_VERSION` 锁定完整包版本。模块在相同发行版、架构和官方开发包的独立阶段构建。媒体模块需满足 AGPL-3.0 或商业许可。
- 官方包目录为配置 `/etc/freeswitch`、日志 `/var/log/freeswitch`、DB/state `/var/lib/freeswitch`、模块 `/usr/lib/freeswitch/mod`、PID/runtime `/run/freeswitch`。WSS 证书从只读 `/run/fastcall-wss-certs` 复制到 `/etc/freeswitch/certs`，镜像内保存无敏感信息的完整包清单、架构、模块 commit 和 SHA-256。
- SIP 是当前唯一电话能力。生产必须启用 SIP，配置旧单 Trunk 或非空 `FASTCALL_SIP_INVENTORY_JSON`、external IP、ESL 强密码及 `FREESWITCH_DIAL_MODE=gateway`；bootstrap、FreeSWITCH、Fast-Call 和 Adapter 按各自职责执行门禁。多 Gateway 共享同一份非 Secret inventory，`FASTCALL_SIP_CREDENTIALS_JSON` 只传 FreeSWITCH。本地 SIP 账号和密码由 `FREESWITCH_LOCAL_USER`、`FREESWITCH_LOCAL_PASSWORD` 渲染为唯一的内部测试用户。WSS 常开为 `:7443`，bootstrap 生成与 `FREESWITCH_DOMAIN` 匹配的证书或复用已有公共证书。
- 共享的 FreeSWITCH 仓库访问 Token 显式保存在受 Git 跟踪的 `deploy/runtime/signalwire_token`，用于一键安装；启动器读取后将权限修正为 `0600`。终端 `SIGNALWIRE_TOKEN` 可优先覆盖且不写入文件。Token 只通过 Docker BuildKit secret `signalwire_token` 使用，不进入 Dockerfile ARG、服务环境或最终镜像。ESL 必须显式配置非默认强密码，Compose ACL 只允许 Adapter 地址且不向宿主机发布 8021。共享网络命名空间仅属于旧 POC，不是统一镜像的默认拓扑。
- `scripts/test_freeswitch_image.sh` 是不发布宿主机端口的镜像级冒烟，覆盖生产负向门禁、官方路径、模块、ESL 认证、SIP 配置渲染、WSS/TLS、真实 SIP REGISTER 摘要认证和错误密码拒绝；它不替代真实运营商 SIP/RTP、双向媒体或 Adapter/Agent 全链路验收。
- Fast-Call 与 Agent schema 均由 SQL 文件管理：全新空库分别使用 `deploy/mysql/fastcall_current_schema.sql` 和 `agent_current_schema.sql`。Compose 不注册 `fastcall-migrate` 或 `agent-init`，不在服务启动时自动迁移。前 Tenant 旧库在项目外备份后使用对应 `*_tenant_upgrade.sql` 显式升级；这是一次性输入，不是通用迁移框架。
- Provider 密钥留在各服务部署环境，不进入 Robot 配置 JSON、审计、Webhook 或文档。
- 本地 `/tmp` 的运行脚本、runtime env、测试 CA 和 HTTPS 接收端只用于验收，不是生产组件。
- `FASTCALL_DISABLE_SSL_CERT_FILE=1` 仅用于本地 Agent 验收，避免测试 CA 覆盖生产 Provider 证书；Webhook Worker 不通过关闭 TLS/HMAC/私网白名单绕过校验。

## 13. 总分文档维护边界

项目只维护根 `README.md`、本总览和 `docs/modules/` 下四份分册，不并行维护其他架构或模块说明。

- 总览负责系统目标、运行单元、接口协作、跨模块事务、安全、基础设施和验证。
- `FASTCALL.md` 负责控制面、Robot Config 和 Console。
- `FASTCALL_ADAPTER.md` 负责拨号、ESL、媒体、核查和挂断。
- `FASTCALL_CORE.md` 负责共享领域、状态机、事务和数据契约。
- `COLLECTION_AGENT.md` 负责 Agent、配置模式和语音业务。

[Tenant 与自适应线路改进记录](TENANT_TRUNK_IMPLEMENTATION.md) 只保存方案、讨论和验收证据，不是当前架构事实源。当前行为直接维护在本总览和四个模块分册中；只有新增独立运行服务或业务模块时才新增分册。生产 GA、真实运营商 SIP/RTP 和 Provider 配额仍为 NO-GO/UNVERIFIED；不得用本地控制面测试替代这些外部证据。

修改接口、状态机、事务或部署边界时，同步更新总览、相关分册和测试。当前行为与未来规划分开描述，验证结论注明覆盖范围，不把跳过或阻塞写成通过。
