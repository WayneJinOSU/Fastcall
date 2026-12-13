# Collection Agent 模块设计

> 维护说明（2026-12-06）：仅维护四份模块文档——`COLLECTION_AGENT.md`、`FASTCALL.md`、`FASTCALL_ADAPTER.md`、`FASTCALL_CORE.md`；其余 docs 均为历史资料，不再同步。

## 1. 职责与独立性

`collection_agents` 是独立 AI 语音服务，基于 Pipecat 提供：

- 标准轮转 Bot、实时 Bot 和 Copilot Bot。
- STT、LLM、TTS Provider 装配与指标。
- 中断、无响应、挂断、语音信箱和多语言处理。
- 通话记录、完整 transcript、业务分析和独立落库。
- Fast-Call 所需 Agent Session slot 与生命周期协议。
- 通话分析完成后回传 Fast-Call（`services/analysis_push.py`，有界重试），用于合并进租户回调。

Agent 不操作外呼 Task/Contact/Call，不连接 ESL，不决定重试，也不依赖 Fast-Call Webhook 或内部 Python 包。

## 2. 当前内部结构

```text
src/collection_agents/
├── bots/
│   ├── standard/                 # 标准轮转编排、生命周期、服务
│   ├── realtime/                 # 实时资源、Provider、指标和观察器
│   ├── copilot/                  # 事件协议与工具调用
│   ├── helpers.py、observers.py、telephony.py
├── processors/
│   ├── common/                   # 无响应、语音信箱、挂断等通用处理器
│   ├── standard/、realtime/、copilot/
├── handlers/                     # 各模式业务动作，不组装 Bot
├── services/                     # Provider、配置、语音信箱和音频资源；analysis_push.py 负责分析回传
├── transport/                    # Telephony/Copilot WebSocket 协议
├── notes/                        # 通话分析与工作流
├── metrics/                      # 通话与 Provider 指标
├── storage/                      # Agent 自有 DB 与通话数据
├── server/                       # FastAPI app、routes、lifespan、warmup
├── infra/                        # 日志、环境、路径、Sentry
├── session_lifecycle.py          # Fast-Call 生命周期客户端协议
├── session_registry.py           # 单 Call slot 与代际占用
└── events.py                     # 内部领域事件
```

根目录资源保持原位：`assets/` 存音频，`templates/streams.xml` 提供 TwiML，`data/` 存本地运行数据。`infra/paths.py` 统一推导这些路径。

## 3. 服务接口

| 接口 | 用途 |
|---|---|
| `WS /ws-v2` | 标准/实时电话 Bot；Fast-Call 也使用该入口 |
| `WS /ws-ai-copilot` | Copilot 事件驱动交互 |
| `GET /state/up` | 存活检查；只检查进程，不依赖外部服务 |
| `GET /state/ready` | 就绪检查；2 秒内完成 MySQL `SELECT 1`，失败返回 503；不验证 STT/LLM/TTS 凭据、模型或真实 Provider 请求，不能据此判定语音链路可用 |
| `GET /internal/v1/call-records` | 统一 Call 的 Agent 记录列表；内部 Bearer 认证、只读 |
| `GET /internal/v1/call-records/summary` | 全局区间汇总；内部 Bearer 认证、只读 |
| `GET /internal/v1/call-records/daily` | 固定 Asia/Shanghai 自然日的指标聚合；内部 Bearer 认证、只读 |
| `GET /internal/v1/call-records/facets` | 实际记录中的 Robot 和 Bot 模式；内部 Bearer 认证、只读 |
| `GET /internal/v1/call-records/{record_id}` | 单条技术记录；内部 Bearer 认证、只读，按归属 scope 过滤 |
| `GET /internal/v1/call-transcripts` | 按 call_uuid + 明确 org/Tenant 读取并合并一段历史对话；内部 Bearer、只读、归属校验 |
| `GET /internal/v1/unassigned-call-records` | 仅供 Fast-Call owner 核查 unassigned/legacy_unassigned，不进入普通 Tenant 报表 |
| `GET /`、`POST /` | 服务信息与 TwiML 响应 |

Fast-Call 使用的 start payload 包含 `callUUID`、`claimGeneration`、`callee`、固定 `config`、`variables`、`robotVersionId` 和 `configHash`，并携带 `organizationId`、`tenantId`、`robotAppId`、`callSource`。只有带 `claimGeneration` 的请求启用 Fast-Call Session 协议；普通 `/ws-v2` 请求保持原流程，新记录显式为 `unassigned`，不归入 default Tenant。

## 4. Fast-Call Session 协议

### 4.1 Slot 与代际

- `(call_id, claim_generation)` 原子 attach。
- 旧代际、已消费代际、活动或清理中的重复 slot 均被拒绝。
- 同一代际最多一次 WebSocket attach。
- Pipeline、Provider、媒体和清理回调全部结束后才释放 slot。

`server/routes.py` 将 slot attach、attached ACK 和 Pipeline 生命周期纳入同一 `try/finally`；attached 后断线、未收到 ACK 时也释放 slot。该路径由目标回归覆盖，不影响普通 `/ws-v2` 的来源语义。

### 4.2 生命周期

1. Agent 收到 start 后保留 slot，发送 `session.attached`，暂不初始化 Pipeline。
2. Fast-Call 持久化 attached 并返回 ACK。
3. Agent 收到 ACK 后才初始化 Provider 和 Pipeline。
4. ready 后发送 `session.ready` 并等待 ACK。
5. pre-ready 本地失败先发送 `session.failed`；ACK 后才关闭。Adapter 终结当前 Call，不做 Session recovery；符合任务 RetryPolicy 时由 Scheduler 创建新 Call 重播。
6. ready 后断线由 Adapter 判定失败并挂断，不做对话恢复。

事件使用稳定 ID：

```text
agent:{call_id}:{claim_generation}:attached
agent:{call_id}:{claim_generation}:ready
agent:{call_id}:{claim_generation}:failed
agent:{call_id}:{claim_generation}:completed
```

Agent 存活期间按协议重试至 ACK。Fast-Call 的技术终态由 FreeSWITCH 兜底，不把 `session.completed` ACK 当作成功前置条件。

## 5. Bot 与 Provider 内部协作

标准链路：

```text
WebSocket 音频 → Telephony Serializer → VAD/轮次与中断
→ STT → LLM → TTS → 音频/文本事件
→ 挂断或无响应策略 → 指标、记录、分析、落库
```

- Provider 创建集中在 `services/`，不进入 Fast-Call 任务模型。
- 固定欢迎语、无响应追问和结束语可以直接进入 TTS，不代表 LLM 已产生有效对话。当前 Standard 链路对单次 LLM 请求级错误（例如 Azure 401）可能只记录 Pipecat `ErrorFrame`，随后仍执行静态无响应与挂断策略，使 `llm_dialogue_turns=0`、prompt/completion tokens 为 0 的通话表现为正常结束；这是已确认的错误传播缺口，不能作为电话技术成功的判据。Provider 鉴权/模型验收必须检查真实 LLM 轮次与错误日志。
- 通用处理器只暴露检测事件，不包含具体响应动作。
- Handler 不反向依赖 Bot 装配。
- 语音信箱检测与留言播放分离，业务结果不改变 Fast-Call 的电话技术结果。
- Agent 的原有落库独立执行，不依赖 Fast-Call WebSocket 存活。
- 保留 Vosk 本地 ASR；不提供 Deepgram shadow 对比，也不再保存 `asr_shadow_compare` 数据。

## 6. 数据边界

Agent 自有主要表：

- `call_record`：技术指标、模型、时长和成本；`call_source` 区分正式外呼、语音测试和普通 WebSocket，并保留历史 `mock_call` 记录的读取兼容，`claim_generation` 保留 Agent 代际，`technical_config.pricing` 保存价格版本、USD 币种和估算标记。`organization_id/tenant_id/robot_app_id/attribution_status` 形成报表隔离边界；attributed 必须归属完整，普通新无归属记录为 unassigned，升级前历史记录为 legacy_unassigned。Console 语音测试不写该表，测试 transcript、日志和事件仍可独立保留；历史 Mock 记录继续从正式 summary/daily BI 排除，普通 WebSocket 不得因来源未知而误删指标。
- `call_transcript`：完整对话消息，含可空 `organization_id/tenant_id/claim_generation/call_source`；新记录写入归属，历史只在无歧义时回填，不猜 Gen。Console 按 Call 将多条底层记录合并为一段对话，不向用户暴露对话段或 Gen 选择。
- `call_analysis`：Agent 原有业务分析结构。

三张表通过 `call_uuid` 关联，但 `call_uuid` 不保证唯一；报表详情使用 `record_id`，统一 Call 页读取该 Call 的全部来源记录。Fast-Call 使用独立的 `outbound_call_analysis.business_result`，不得复用或改写 Agent 旧 `call_analysis` 的结构。

当前 MySQL 结构以 `deploy/mysql/agent_current_schema.sql` 为准。前 Tenant 旧库需在停写窗口备份并显式执行 `deploy/mysql/agent_tenant_upgrade.sql`；transcript 归属升级使用 `deploy/mysql/agent_transcript_scope_upgrade.sql`，只回填归属唯一无歧义的历史记录。再用 `scripts/backfill_agent_tenancy.py` 先 dry-run、后按可靠 Call 关系回填；脚本只处理归属完整为空的 legacy_unassigned 记录，不覆盖已归属或新 unassigned 记录。MySQL CHECK 拒绝归属不完整的 attributed 记录，也拒绝给 unassigned/legacy_unassigned 写入部分归属。历史 NULL 来源在报表中归为未分类，`console-test-%` 归为语音测试，不能给 `call_uuid` 直接增加唯一约束。

BI 按固定 Asia/Shanghai 自然日聚合，日界线由 `zoneinfo` 转为 UTC `[start,end)`。每日总量使用一次条件聚合；TTFB 每日独立采样最近最多 1000 条记录并计算平均/P50/P80/P95，禁止平均每通或每日分位数。语音信箱占比按非空 `call_uuid` 的逻辑 Call 去重，平均轮次只使用轮次非空记录；无分母时返回 NULL。

完整对话、号码、变量和录音不得因为 Fast-Call 集成而进入客户 Webhook。

正常外呼的整通 WAV 由 Adapter 在接听后通过 FreeSWITCH `uuid_record` 写入 `/var/log/freeswitch/fastcall-{call_id}.wav`，由 `freeswitch-logs` 卷持久化。Agent 不复制音频、不负责录音存储、下载或生命周期管理；分析回传仍只包含白名单摘要，不包含录音。

**分析回传（2026-12 起）**：`_build_collection_note` 保存本地分析后调用 `push_analysis_to_fastcall`，向 Adapter `POST /internal/v1/calls/{call_id}/analysis` 推送（Bearer Agent token，`FASTCALL_ADAPTER_INTERNAL_URL` 默认 `http://adapter:8767`）。该地址是静态配置；多 Cell 环境的共享 Service 可将请求送到任一 Cell，接口按 Call/generation 写共享 MySQL，并不保证回到 Call 所属 Adapter。请求带 `claim_generation`、`analysis_id=analysis:{call_id}:{generation}`、`version` 与 `has_valid_dialogue`；仅白名单摘要字段（summary/tags/intent/label/businessResult，单字段最长 2000 字符），内部 workOrderId、call UUID、transcript 不透出。最多 3 次指数退避重试，失败只记录日志，不影响本地落库与通话。Fast-Call 侧在 60 秒窗口内把分析合并进 `contact.completed`；超时按无分析发送，不再补发。

## 7. 启动、资源与配置

- 本地入口为根 `main.py`，默认端口 8765；部署可按环境使用其他端口。
- 常用模块入口为 `collection_agents.server.app:app`。
- Provider 密钥、Fast-Call Agent token 和 DB 配置沿用现有环境变量。
- 静态资源和运行数据不得通过包迁移改变位置；镜像和文档不得包含 `.env` 或本地运行数据。
- Agent 只支持 MySQL。所有运行方式都必须设置 `DATABASE_URL=mysql+pymysql://...`；缺失或其他数据库协议会在启动时直接失败，不再提供默认数据库、SQLite 自动建表或 SQLite 历史迁移。
- `APP_ENV=prod` 和非空 `FASTCALL_AGENT_TOKEN` 仍是独立部署的标准配置；MySQL 表必须由运维预先创建，服务不自动建表。进程环境变量优先于根目录 `.env`，避免部署环境被本地文件覆盖。

### 7.1 Agent-only Compose

`deploy/collection-agent-compose.yaml` 只启动 Agent，不创建 MySQL，也不依赖 Fast-Call、Adapter 或 FreeSWITCH 容器。它使用预构建镜像，不默认触发镜像构建；这是单宿主机的独立运行和验收入口，不是多节点编排。

```bash
cp deploy/collection-agent.env.example deploy/.env.collection-agent
# 填写外部 MySQL、与 Adapter 相同的 FASTCALL_AGENT_TOKEN、Adapter 地址和 Provider 密钥。
docker compose --env-file deploy/.env.collection-agent \
  -f deploy/collection-agent-compose.yaml up -d
curl --fail http://127.0.0.1:8765/state/ready
```

MySQL 必须先导入 `deploy/mysql/agent_current_schema.sql`，Agent 不会自动创建 MySQL 表。默认只绑定宿主机 `127.0.0.1:8765`；跨宿主机部署时改为私网地址并用防火墙限制为 Adapter/API 来源，不要为了联通直接开放公网。Fast-Call 侧设置 `COLLECTION_AGENT_WS_URL=ws://<agent-host>:8765/ws-v2` 和 `COLLECTION_AGENT_HTTP_URL=http://<agent-host>:8765`，Agent 侧 `FASTCALL_ADAPTER_INTERNAL_URL` 必须指向实际 Adapter。

`/app/data` 与 `/app/assets/generated_tts` 是可写的本地音频缓存，不是通话事实源。Vosk 仅在使用本地 ASR 时需要；宿主机模型目录必须包含 `vosk-model-small-es-0.42`，否则修改 Compose 中的 `VOSK_MODEL_PATH` 与挂载保持一致。

### 7.2 Kubernetes 多副本

`deploy/k8s/collection-agent-deploy.yaml` 是 Deployment + ClusterIP Service + PDB 模板，由 `scripts/render_collection_agent_deploy.py` 使用进程环境变量渲染，不依赖 `envsubst`。默认两副本、滚动升级 `maxUnavailable=0`、跨节点尽量打散，并保留 300 秒终止时间和 10 秒 `preStop`，用于长 WebSocket 通话排空；正在进行的通话不会跨 Pod 迁移。

部署前置条件：

- 已创建 namespace 和 `collection-agent-secret`，Secret 至少包含 `DATABASE_URL`、`FASTCALL_AGENT_TOKEN`，以及实际使用的 Provider 密钥。不要把 Secret 内容写入渲染清单。
- 已创建可被所有候选节点读取的 `collection-agent-models` PVC，通常为 `ReadWriteMany`；其中包含 `VOSK_MODEL_PATH` 指向的模型。PVC 由集群存储系统预置，不在模板内假设 StorageClass。不使用 Vosk 时可移除 models 卷与对应挂载。
- 镜像必须包含 `/state/ready` 和 MySQL-only 存储实现；不能使用旧镜像冒充新制品验收。

```bash
export PROJECT=fastcall
export COLLECTION_AGENT_IMAGE=registry.example.com/fastcall/collection-agent:<immutable-tag>
export COLLECTION_AGENT_VERSION=<immutable-tag>
# 可按需设置 COLLECTION_AGENT_MODELS_PVC、FASTCALL_ADAPTER_INTERNAL_URL 和资源值。
python3 scripts/render_collection_agent_deploy.py | kubectl apply -f -
kubectl -n "$PROJECT" rollout status deployment/collection-agent
```

同一 namespace 的 Adapter/API 分别使用 `ws://collection-agent/ws-v2` 与 `http://collection-agent`；Agent 默认回传 `http://fastcall-adapter:8767`。Service 保持 ClusterIP，不提供原清单中的公网 Ingress。每通电话建立 WebSocket 后固定在一个 Pod，无需 sticky session；进程内 slot registry 只保护该 Pod 上的 attach，不需要为 Agent 横向扩容引入 Redis。当前 Adapter 已按 Cell 多实例部署，Call 在正常 dispatch 路径中固定 Cell，媒体启动前由所属 Adapter 校验 Cell/incarnation；共享 MySQL 的 Call/claim 状态和固定 `claim_generation` 再阻止第二个 Claim。Agent Pod 内的 slot registry 不是跨实例锁，Agent `/ws-v2` 与 `session-claim` 边界自身也不提供完整的 Cell fencing，不能拒绝所有“错误 Cell 的第一次 Claim”；调用方必须走 Call 所属 Adapter 的正常链路，不能把数据库 Claim 唯一性误当成完整的跨 Cell 隔离。

每 Pod 的 `data` 和 `generated_tts` 使用 `emptyDir`，缓存可丢失并可独立重建，不能挂载共享可写 PVC 让多个进程竞争同一个 JSON registry。资源默认值只是起始配置，正式容量需按单 Pod 通话并发、Vosk/RNNoise 内存和数据库连接数压测；本轮不自动配置 HPA。

## 8. 测试与修改约束

- Agent 单元测试主要位于 `tests/unit/test_*.py`，保持现有根级布局。部分 SQL 单元测试使用内存 SQLite 作为隔离夹具，但生产包不包含 SQLite 后端、默认路径或迁移代码；服务运行与部署验收只支持 MySQL。
- Provider 集成测试和 load 测试分别位于 `tests/integration/`、`tests/load/`。
- 当前已有一项既有 Realtime `_observer` 错误：`test_realtime_pre_session_audio`。除非任务专门修复该问题，不得把它混入 Fast-Call 改造。
- 修改 `session_lifecycle.py` 或 `session_registry.py` 时必须覆盖 ACK、历史代际兼容、重复 slot、pre-ready 失败终结和清理顺序；不得重新引入同 Call Session recovery。
- 修改 Bot 业务时不得破坏普通 `/ws-v2` 流程，也不得要求 Fast-Call 为业务分析复制分类逻辑。

## 9. 配置模式与运行行为

### 9.1 新旧配置分流

- `data.config.schema_version == "robot-app/v1"` 进入新契约编译和严格变量校验。
- 其他完整配置进入旧链路，保留默认 Provider、模型、语言和音色的兼容行为。
- `robotCode` 只用于标识和追溯，不参与模式选择；不得因为旧请求存在 `config.code` 就切换为远程配置。
- Fast-Call 直接下发固定配置、变量和版本信息，Agent 不持有 Resolve Token，不调用 Robot Config Service。

新契约的编译顺序：

```text
校验版本元数据与 configHash
→ 校验 data.variables
→ 应用可选变量默认值
→ 渲染 Prompt 和完整 Flow
→ 检查残留 {{...}}
→ 无损编译为现有运行配置
→ 创建 CallConfigManager 和 Pipeline
```

变量校验失败、配置哈希不匹配、残留模板或本地部署资源不匹配时，不得创建 Pipeline。Managed 模式禁止回退到默认 Provider、模型或音色；旧请求才使用原兼容默认值。

### 9.2 三种 Bot 模式

| 模式 | 交互与适用场景 | 关键内部能力 |
|---|---|---|
| Standard | 用户说→模型思考→机器人回应的轮转式对话 | 完整上下文、工具调用、打断、无响应、留言和指标 |
| Realtime | 流式边说边听，适合低延迟自然交互 | RNNoise、Realtime Provider、轮次监控、优雅挂断 |
| Copilot | 事件驱动的 AI 助手 | `action.create`、文本/音频/心跳/done、动态配置和工具调用 |

配置消费必须与声明能力一致：上下文轮次、欢迎超时、结束与挂断、无响应、语音信箱、打断和最大时长不能只保存到页面而没有实际行为。未实现的配置行为应在页面和验收中明确标为未支持。

### 9.3 记录与可追溯

- `config.code`、版本 ID 和 config hash 用于通话追溯。
- 记录实际 ASR、LLM、TTS Provider/模型及配置或变量错误码，避免记录完整敏感变量。
- 默认无响应流程为检测静默→生成并播放对应语言留言→按配置挂断；最大次数、时长和结束语以运行配置为准。
- `allow_interruptions` 和 `max_call_duration_sec` 由远程配置驱动，不再读取进程环境中的旧同名默认值。

## 9.4 镜像构建依赖

Realtime RNNoise 固定使用与当前 Pipecat 调用兼容的 `pyrnnoise==0.3.8` 和 `audiolab==0.3.6`。该版本提供 manylinux x86_64 wheel，标准 `deploy/Dockerfile-collection-agent` 已于 2026-12-08 完整构建并通过实际 RNNoise 降噪处理验证，不再使用 `docker cp` 作为部署方式。NLTK `punkt_tab` 使用最多 3 次非交互下载重试，以处理 GitHub 短暂断连。生产构建仍应使用内部制品/PyPI 镜像保存已验证 wheel，避免上游可用性影响发布。Dockerfile 的 `PIP_INDEX_URL` build arg 默认显式使用阿里云 PyPI 镜像，也可覆盖为内部镜像或官方 PyPI，避免 Docker builder 的隐式索引配置导致依赖版本不一致。

真实 PSTN 验收曾观察到：对端挂断后，标准 Bot 在 WebSocket 已关闭时继续发送 `completed`，随后路由层误发 `failed`，与 `CHANNEL_DESTROY` 竞争会把正常通话误报为 `AI_PROVIDER_FAILED`。当前 `SessionLifecycle.completed` 仅对可明确识别的断连异常按本地正常收尾处理，并抑制其后的 `failed`；`attached/ready` 断连和其他异常仍向上抛出。Transcript、指标和分析保存继续独立执行，不依赖该 ACK。

## 10. 基础设施与验收约束

- FreeSWITCH 与 Adapter 使用独立容器和受控网络；ESL 通过强密码与 Adapter 专用 ACL 放行，不向宿主机发布 8021。不得在验收中为了省事放宽生产 ACL 或 dialplan。
- `mod-audio-stream` 固定 commit `a25fb1fe530ec6a612d321ff04f70be69b1a257c`，部署需满足 AGPL-3.0 或商业许可。
- 本地 `/tmp` 下的运行脚本、runtime env、测试 CA 和 Webhook 接收端只用于验收，不属于生产组件；敏感配置不得输出或提交。
- `FASTCALL_DISABLE_SSL_CERT_FILE=1` 仅用于本地 Agent 验收，防止测试 CA 覆盖生产 Provider 证书；Webhook Worker 仍按既有安全链路使用测试 CA。
- 语音验收应使用明确的 8kHz 单声道 PCM 输入，不能只验证音频文件存在；还需确认 STT 转写、LLM 回复、TTS 播放、通话指标和 transcript 落库。

## 11. 新契约到现有运行配置的映射

| `robot-app/v1` 配置 | 现有运行配置 |
|---|---|
| `app.code/name` | `config.code/name` |
| 本次请求 `data.variables` | `config.variables` |
| `prompt.system_template` | `promptConfig.content` |
| `llm.provider/model` | `modelConfig.provider/name` |
| `llm.temperature/context_rounds/max_tokens` | `modelConfig.config.temperature/contextRounds/maxTokens` |
| `llm.top_p` | `modelConfig.config.topP` |
| `llm.timeout_ms` | `modelConfig.config.llmTimeoutSecs`（毫秒转秒） |
| `tts.voice_id` | `tts.name` |
| `tts.speed/volume` | `ttsConfig.rate/volume` |
| 其余 `tts` 字段 | `config.tts` |
| `flow` | `flowConfig`，节点和子字段无损保留 |
| 应用版本 ID | `config.robotVersionId` |

`allow_interruptions` 和最大时长由新配置链路驱动；旧请求链路在兼容期保持原行为。新配置不得与请求中的其他局部配置合并，Resolve/编译失败时直接使用错误，不回退到代码默认供应商、模型或音色。

## 12. 火山引擎 ASR/TTS WebSocket

- `services/volcengine_stt.py` 使用 `wss://openspeech.bytedance.com/api/v3/sauc/bigmodel` 的 full-client/audio-only 二进制协议，持续发送重采样后的 PCM16LE、单声道、16kHz 音频，并把中间结果和 `definite` 最终结果分别映射为 `InterimTranscriptionFrame` 与 `TranscriptionFrame`。只支持 `X-Api-Key`，不提供 V2 或旧配置别名。
- `services/volcengine_tts.py` 使用 `wss://openspeech.bytedance.com/api/v3/tts/bidirection`，一条连接内串行执行多个合成 Session，输出 PCM16LE、单声道、8kHz；用户打断发送 `CancelSession`，结束使用 `FinishSession` 和 `FinishConnection`。**StartSession 只在开启新 session 时发送，同一 session 的后续文本仅发送 TaskRequest**；服务端 session 结束/取消/失败、用户打断、连接断开时清理 `_session_id` 跟踪，避免同连接重复 StartSession 触发 `session number limit exceeded: 1` 导致多句回复无声。
- ASR 与 TTS 共用 `VOLCENGINE_API_KEY`，`tts.voice_id` 必填。ASR 的 `provider_config.resource_id` 默认 `volc.seedasr.sauc.duration`，TTS 的 `provider_config.resource_id` 默认 `seed-tts-2.0`。Provider 均配置为 `volcengine`，模型和音色必须在 capability catalog 中启用。
- `provider_config.url` 可覆盖默认地址。凭据不进入 Robot JSON 或媒体 URL。
- **ASR 保活**：`keepalive_timeout=2.0`、`keepalive_interval=1.0`，空闲 2 秒即补静音包。否则开场白播放期间（约 10 秒无音频包）会被服务端以 `Timeout waiting next packet` 结束会话，导致用户首句话零转写、机器人静默。
- 注意：官方文档中 ASR 的 `audio.language` 参数仅流式输入模式（`bigmodel_nostream`）生效；双向流式接口默认模型识别中英文及方言，非中英文外呼需将 `asr.provider_config.url` 覆盖为 nostream 地址并实测。
- 单元测试覆盖协议、连续音频、最终/中间转写、同 Session 多文本仅一次 StartSession、取消和清理。2026-11-29 已用真实火山凭据通过多通完整四轮对话验收（含优雅挂断与冷启动场景）。
- 固定语音信箱缓存资源仍只支持 Cartesia，火山 TTS 按既有行为回退实时合成。火山 ASR/TTS 的价格未内置，成本报表在没有价格配置前不得当作供应商账单。
