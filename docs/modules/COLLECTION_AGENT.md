# Collection Agent 模块设计

## 1. 职责与独立性

`collection_agents` 是独立 AI 语音服务，基于 Pipecat 提供：

- 标准轮转 Bot、实时 Bot 和 Copilot Bot。
- STT、LLM、TTS Provider 装配与指标。
- 中断、无响应、挂断、语音信箱和多语言处理。
- 通话记录、完整 transcript、业务分析和独立落库。
- Fast-Call 所需 Agent Session slot 与生命周期协议。
- 本地分析尝试后回传 Fast-Call（`services/analysis_push.py`，含失败 fallback 和有界重试），用于合并进租户回调。

Agent 不操作外呼 Task/Contact/Call，不连接 ESL，不决定重试，也不依赖 Fast-Call Webhook 或内部 Python 包。

## 2. 当前内部结构

- `bots/`：Standard、Realtime、Copilot 的编排、Provider 协作和模式特定行为。
- `processors/`、`handlers/`：无响应、语音信箱、挂断等通用处理器和业务动作。
- `services/`：Provider、运行配置、语音信箱、音频资源和分析回传。
- `transport/`：Telephony/Copilot WebSocket 协议；`text/`：文本归一化。
- `notes/`、`metrics/`、`storage/`：分析、指标和 Agent 自有数据。
- `server/`：FastAPI、生命周期、就绪检查和只读报表路由；`infra/`：日志、环境和路径。
- `session_lifecycle.py`、`session_registry.py`：Fast-Call 生命周期协议和进程内 slot。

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

Fast-Call 使用的 start payload 包含 `callUUID`、`claimGeneration`、`callee`、固定 `config`、`variables`、`robotVersionId`、`configHash`，以及 snake_case 的 `organization_id`、`tenant_id`、`robot_app_id`。只有带 `claimGeneration` 的请求启用 Fast-Call Session 协议并推断为 `fastcall_outbound`；历史 Mock 才显式携带 `callSource=mock_call`。普通 `/ws-v2` 请求保持原流程，新记录显式为 `unassigned`，不归入 default Tenant。

## 4. Fast-Call Session 协议

### 4.1 Slot 与代际

- `(call_id, claim_generation)` 原子 attach。
- 旧代际、已消费代际、活动或清理中的重复 slot 均被拒绝。
- 同一代际最多一次 WebSocket attach。
- Pipeline、Provider、媒体和清理回调全部结束后才释放 slot。

`server/routes.py` 将 slot attach、attached ACK 和 Pipeline 生命周期纳入同一 `try/finally`；attached 后断线、未收到 ACK 时也释放 slot，不影响普通 `/ws-v2` 的来源语义。

### 4.2 生命周期

1. Agent 收到 start 后保留 slot，发送 `session.attached`，暂不初始化 Pipeline。
2. Fast-Call 持久化 attached 并返回 ACK。
3. Agent 收到 ACK 后才初始化 Provider 和 Pipeline。
4. ready 后发送 `session.ready` 并等待 ACK。
5. pre-ready 本地失败先发送 `session.failed`，收到 ACK 后关闭。
6. ready 后断线按当前生命周期异常路径收尾，不做对话恢复；Call 的通道终结与重试由 Adapter/Scheduler 负责。

事件使用稳定 ID：

```text
agent:{call_id}:{claim_generation}:attached
agent:{call_id}:{claim_generation}:ready
agent:{call_id}:{claim_generation}:failed
agent:{call_id}:{claim_generation}:completed
```

Agent 存活期间按协议重试至 ACK。Fast-Call 的技术终态由 FreeSWITCH 兜底，不把 `session.completed` ACK 当作成功前置条件。生命周期日志记录事件发送结果、耗时、ACK 与超时重试；挂断信令记录是否实际发送及 WebSocket 状态，不以“开始发送”日志冒充送达证据。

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

正式通话录音归 Adapter，Agent 不提供录音下载或生命周期管理，分析回传也不包含录音。为诊断 AI 音频卡顿，可通过 `COLLECTION_AGENT_PCM_CAPTURE_ENABLED=true` 临时启用 Agent 侧出站 PCM 采集：在 Pipecat 二进制消息成功写入 WebSocket 后，将原始 8 kHz、PCM16、单声道音频按发送顺序写入 `COLLECTION_AGENT_PCM_CAPTURE_DIR/{call_id}-{session_id}.wav`（默认 `/app/data/recordings`，`session_id` 为每次 Session 独立的随机 ID，避免重试覆盖），同名 `.json` 保存首帧时间、每条二进制消息（含成功、失败和跳过尝试）的相对单调时间与处理结果、字节数及丢弃计数。WAV 本身只拼接成功写入的 PCM，不自动补发送间隔或缺失段；对比时必须使用 sidecar 时间轴，且只有 `status=complete` 才能直接做完整内容对齐，任何发送失败、跳过、丢弃或写盘错误都会标为 `degraded`。采集使用独立写盘线程和有界队列，不改变文本信令、挂断或发送失败语义；队列写满或写盘失败时只降低诊断文件完整性，不阻塞媒体发送，收尾等待最多 5 秒，超时后由后台线程继续完成。该文件用于与 Adapter/FreeSWITCH 录音做时间对齐和内容对比，不是正式录音，也不证明公网 RTP 或接听端实际听感。

**分析回传**：`_build_collection_note` 在本地分析尝试后调用 `push_analysis_to_fastcall`，失败时也可能推送 fallback。请求使用 Bearer Agent token，目标为静态 `FASTCALL_ADAPTER_INTERNAL_URL`（默认 `http://adapter:8767`）；多 Cell 环境的共享 Service 可将请求送到任一 Cell，接口按 Call/generation 写共享 MySQL，不保证回到 Call 所属 Adapter。DTO 包含 `claim_generation`、`analysis_id=analysis:{call_id}:{generation}`、`version=1` 和 `has_valid_dialogue`；后者缺省为 `true`，调用方未显式传入时可能高估有效对话，属于当前限制。公开摘要仅含 `summary/tags/businessResult/business_result`，`intent/label` 也归一为 `tags`，单字段最长 2000 字符；workOrderId、call UUID、transcript 和录音不透出。最多 3 次指数退避，失败只记录日志，不影响本地落库与通话。Fast-Call 在 60 秒窗口内合并进 `contact.completed`，超时按无分析发送，不再补发。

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
# Compose 当前透传 Deepgram/Cartesia/ElevenLabs/OpenAI/OpenRouter/Deepseek/Azure/Volcengine；
# 其他 Provider 需先在 environment 中补充对应密钥，不能只写入 env 文件。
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

每 Pod 的 `data` 和 `generated_tts` 使用 `emptyDir`，缓存可丢失并可独立重建，不能挂载共享可写 PVC 让多个进程竞争同一个 JSON registry。临时 PCM 采集也位于 Pod 的 `emptyDir`，必须在 Pod 重建前取回；它不是生产录音持久化方案。

## 8. 测试与修改约束

- Agent 单元测试主要位于 `tests/unit/test_*.py`，保持现有根级布局。部分 SQL 单元测试使用内存 SQLite 作为隔离夹具，但生产包不包含 SQLite 后端、默认路径或迁移代码；服务运行与部署验收只支持 MySQL。
- Provider 集成测试和 load 测试分别位于 `tests/integration/`、`tests/load/`。
- 当前已有一项既有 Realtime `_observer` 错误：`test_realtime_pre_session_audio`。除非任务专门修复该问题，不得把它混入 Fast-Call 改造。
- 修改 `session_lifecycle.py` 或 `session_registry.py` 时必须覆盖 ACK、历史代际兼容、重复 slot、pre-ready 失败终结和清理顺序；不得重新引入同 Call Session recovery。
- 修改 Bot 业务时不得破坏普通 `/ws-v2` 流程，也不得要求 Fast-Call 为业务分析复制分类逻辑。

## 9. 配置模式与运行行为

### 9.1 新旧配置分流

- `data.config.schema_version == "robot-app/v1"` 直接进入新配置读取；其他完整配置走旧兼容链路。`robotCode` 只用于标识，不参与模式选择。
- Fast-Call 在上游完成严格配置、变量和版本校验并下发固定 JSON；Agent 不持有 Resolve Token，不调用 Robot Config Service。
- Agent 直接读取 `app.code/name`、`prompt.system_template`、`flow`、`asr`、`llm`、`tts`，不存在本地 configHash 校验、完整模板编译或旧字段映射流程。缺失变量可保留 `{{...}}`，`llm.context_rounds` 当前未消费。
- 当前配置不会禁止 Provider 回退：未知 ASR/LLM Provider 仍有兼容回退路径。这是配置强制性的已知缺口，不能写成已实现保证。

### 9.2 三种 Bot 模式

| 模式 | 交互与适用场景 | 关键内部能力 |
|---|---|---|
| Standard | 用户说→模型思考→机器人回应的轮转式对话 | 完整上下文、打断、无响应、留言和指标；不注册 function tools |
| Realtime | 流式边说边听，适合低延迟自然交互 | RNNoise、Realtime Provider、轮次监控、优雅挂断 |
| Copilot | 事件驱动的 AI 助手 | `action.create`、文本/音频/心跳/done、动态配置和工具调用 |

不同模式的实际行为以各自 orchestrator 为准，不能仅因配置字段已保存就推断运行时已消费；控制面发布能力另由 capability catalog 限制。

### 9.3 记录与可追溯

- 新配置使用 `app.code`，旧配置使用 `config.code`；版本 ID 与生命周期中的 config hash 用于跨服务追溯，Agent `call_record` 不单独保存 config hash。
- 记录实际 ASR、LLM、TTS Provider/模型及配置或变量错误码，避免记录完整敏感变量。
- 默认无响应流程为检测静默→生成并播放对应语言留言→按配置挂断；最大次数、时长和结束语以运行配置为准。结束语停止发声后的短延迟挂断等待期间不重建 25 秒 fallback，避免 Pipeline 结束后残留挂断任务。优雅挂断通过绑定 `PipelineTask.queue_frame(EndFrame())` 的回调从根结束整条 Pipeline，不再从中间节点继承偶然帧方向；根结束回调失败时保留未完成状态。
- 当前 `call_policy.allow_interruptions` 和 `max_call_duration_sec` 没有被运行代码消费：Standard 使用进程环境打断配置，最大时长仍默认 180 秒；Realtime 的打断为硬编码关闭。这是已确认的配置生效缺口。

## 9.4 Standard 打断准入门

`STANDARD_BARGE_IN_GATE_MODE` 支持 `off`（默认）、`shadow`、`enforce`。只有 `ALLOW_INTERRUPTIONS=true` 且模式非 `off` 时装配；`shadow` 记录判定但放行全部转写，`enforce` 才实际隔离候选。Realtime 和 Copilot 不使用该门控。

启用后，原始输入在 STT 前按 32ms PCM 窗口计算 RMS dBFS，以 VAD 语音段关联 ASR 候选，并使用动态底噪、持续有效发声和两个以上正常用户语音段形成的主说话人基线进行判定。机器人未播报时保持原转写行为；播报态 interim 默认要求中文 2 字或拉丁语系 2 词，且归一化文本稳定 150ms，final 可处理单字命令。TTS 文本参考覆盖 LLM 流式文本、`TTSSpeakFrame` 和固定留言上下文，长候选 N-gram 覆盖率达到阈值时确认为回声。被拒绝候选的迟到 final 继续隔离，新 VAD 语音段可重新判定；VAD start/stop 及门控前的日志、静默和留言检测始终保留原始帧。

主要配置：`STANDARD_BARGE_IN_ACOUSTIC_ENABLED`、`STANDARD_BARGE_IN_INTERIM_STABLE_MS`、`STANDARD_BARGE_IN_NOISE_MARGIN_DB`、`STANDARD_BARGE_IN_BASELINE_MAX_DROP_DB`、`STANDARD_BARGE_IN_ECHO_MIN_SCORE`。声学门控使用本地 VAD 语音段，不宣称完成说话人身份识别；免提回声、远场人声和轻声用户仍需分别做真实环境验收。`tests/integration/test_cartesia_barge_in_gate.py` 在显式设置 `RUN_CARTESIA_INTEGRATION=1` 且配置 Cartesia 凭据后，执行 TTS WAV → Cartesia STT → 回声门控的真实 Provider 验证。

## 9.5 镜像构建依赖

Realtime RNNoise 固定使用 `pyrnnoise==0.3.8` 和 `audiolab==0.3.6`。NLTK `punkt_tab` 使用最多 3 次非交互下载重试；Dockerfile 的 `PIP_INDEX_URL` build arg 默认使用阿里云 PyPI 镜像，可覆盖。

`SessionLifecycle.completed` 仅对可明确识别的断连异常按本地正常收尾处理，并抑制其后的 `failed`；`attached/ready` 断连和其他异常仍向上抛出。Transcript、指标和分析保存继续独立执行，不依赖该 ACK。

## 10. 验收约束

真实语音验收应使用 8kHz 单声道 PCM 输入，并同时确认 STT 转写、有效 LLM 回复、TTS 播放、Provider 错误日志、通话指标和 transcript 落库；容器健康、音频文件存在或静态话术播放均不能替代这些证据。

## 11. 火山引擎 ASR/TTS WebSocket

- `services/volcengine_stt.py` 使用 `wss://openspeech.bytedance.com/api/v3/sauc/bigmodel` 的 full-client/audio-only 二进制协议，持续发送重采样后的 PCM16LE、单声道、16kHz 音频，并把中间结果和 `definite` 最终结果分别映射为 `InterimTranscriptionFrame` 与 `TranscriptionFrame`。只支持 `X-Api-Key`，不提供 V2 或旧配置别名。
- `services/volcengine_tts.py` 使用 `wss://openspeech.bytedance.com/api/v3/tts/bidirection`，一条连接内串行执行多个合成 Session，输出 PCM16LE、单声道、8kHz；用户打断发送 `CancelSession`，结束使用 `FinishSession` 和 `FinishConnection`。**StartSession 只在开启新 session 时发送，同一 session 的后续文本仅发送 TaskRequest**；服务端 session 结束/取消/失败、用户打断、连接断开时清理 `_session_id` 跟踪，避免同连接重复 StartSession 触发 `session number limit exceeded: 1` 导致多句回复无声。
- ASR 与 TTS 共用 `VOLCENGINE_API_KEY`，`tts.voice_id` 必填。ASR 的 `provider_config.resource_id` 默认 `volc.seedasr.sauc.duration`，TTS 的 `provider_config.resource_id` 默认 `seed-tts-2.0`。Provider 均配置为 `volcengine`，模型和音色必须在 capability catalog 中启用。
- `provider_config.url` 可覆盖默认地址。凭据不进入 Robot JSON 或媒体 URL。
- **ASR 保活**：`keepalive_timeout=2.0`、`keepalive_interval=1.0`，空闲 2 秒即补静音包。否则开场白播放期间（约 10 秒无音频包）会被服务端以 `Timeout waiting next packet` 结束会话，导致用户首句话零转写、机器人静默。
- 注意：官方文档中 ASR 的 `audio.language` 参数仅流式输入模式（`bigmodel_nostream`）生效；双向流式接口默认模型识别中英文及方言，非中英文外呼需将 `asr.provider_config.url` 覆盖为 nostream 地址并实测。
- 单元测试覆盖协议、连续音频、最终/中间转写、同 Session 多文本仅一次 StartSession、取消和清理。
- 固定语音信箱缓存资源仍只支持 Cartesia，火山 TTS 按既有行为回退实时合成。火山 ASR/TTS 的价格未内置，成本报表在没有价格配置前不得当作供应商账单。
