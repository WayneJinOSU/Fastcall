# Fast-Call Adapter 设计

> 维护说明（2026-12-06）：仅维护四份模块文档——`COLLECTION_AGENT.md`、`FASTCALL.md`、`FASTCALL_ADAPTER.md`、`FASTCALL_CORE.md`；其余 docs 均为历史资料，不再同步。

## 1. 职责与核心不变量

`fastcall_adapter` 是独立电话运行面服务和镜像，负责：

- 对预留 Call 做最终拨号授权，并按 Call 固定的 Trunk 发送一次 originate。
- FreeSWITCH ESL 命令、事件、通道关联、恢复和核查。
- **Gateway 配置单写者下发**（TrunkProvisioner：解密渲染、原子写、killgw/rescan、周期 reconciliation）、独立健康观测、技术故障计数和恢复证据。
- Agent Claim、attach/ready/failed/completed 及媒体和挂断。
- Admin review 的实际通道检查与结果事务。
- 取消挂断指令的即时处理、租约恢复和周期对账。

最重要约束：**只有当前进程内已完成 `reserved + send_state=NONE → 数据库提交 → STARTED` 的上下文才能发送一次 originate。重启、核查和恢复没有补发权限。**

Adapter 不决定联系人重试，不拥有 Open API、Console、Robot 管理或 Scheduler。

## 2. 当前内部结构

```text
src/fastcall_adapter/
├── api/
│   ├── app.py                    # 独立 FastAPI 工厂和 UOW 组合根
│   ├── dependencies.py           # Admin/Adapter/Agent 认证与 UOW 注入
│   ├── errors.py、schemas.py
│   └── routes/
│       ├── health.py
│       ├── dispatch.py
│       ├── sessions.py
│       ├── media.py
│       ├── review.py
│       └── hangup.py
├── application/
│   ├── dispatch.py               # 拨号栅栏与单次发送上下文
│   ├── cells.py                  # 默认 Cell 注册、心跳和 incarnation fencing
│   ├── media.py                  # Agent/FreeSWITCH 会话和媒体编排
│   ├── media_bridge.py           # PCM 组帧、队列、背压和事件协调
│   ├── telephony_events.py       # 电话事件、原始 SIP/Q.850 事实与状态推进
│   ├── trunk_health.py           # 健康观测、技术故障与恢复证据；线路清单来自 DB，成功回写 health_observed_config_revision
│   ├── trunk_provisioning.py     # 唯一 Gateway 配置写者：渲染/原子写/rescan/回写 apply 状态
│   ├── dial_numbers.py           # 被叫 E.164 校验 + 前导 + 替换（ originate 前纯函数）
│   ├── call_checks.py            # 恢复、过期核查和 Admin review
│   └── hangup.py                 # 即时挂断与持久化对账
├── infrastructure/
│   ├── dispatch_repository.py    # 授权、acknowledge、checking
│   ├── telephony_repository.py   # 通道关联与状态更新
│   ├── hangup_repository.py      # 专用事件领取、租约与完成状态
│   ├── cell_repository.py        # Cell 注册代际和心跳持久化
│   ├── gateways/esl.py           # FreeSWITCH ESL Gateway 与按 Trunk originate
│   ├── health_repository.py    # 返回完整 SipTrunkModel（含 register/config_revision）
│   ├── database.py               # Adapter 所需 schema 启动检查
│   ├── crypto.py                 # 环境配置到 core crypto 的工厂
│   └── uow.py                    # core + dispatch/telephony/hangup
├── settings.py                   # 仅 Adapter 所需配置
└── main.py                       # 组合根、ESL/媒体/核查任务监护
```

Application 不依赖 FastAPI 或 SQLAlchemy。`media_bridge.py` 只处理通用媒体编排，不是 DAO；ESL 和外部客户端归 Gateway/Infrastructure。

## 3. 独立应用与接口

Adapter 使用 `fastcall_adapter.api.app.create_app()`，不 import 控制面应用。主要业务路由如下，另有 FastAPI 默认文档端点：

| 路由 | 用途 | 凭据 |
|---|---|---|
| `/up`、`/state/up` | 进程存活 | 内部健康检查 |
| `/ready`、`/state/ready` | DB、FreeSWITCH、Agent 进程可达性及 SIP 能力；共同依赖和 SIP 均可用时返回 ready。Agent `/state/up` 不代表其 DB、模型或 Provider 已就绪 | 内部健康检查 |
| `POST /internal/v1/calls/{call_id}/dispatch` | 预留 Call 拨号请求；检查 SIP 能力，遗留 Mock origin 明确拒绝拨号 | Adapter token |
| `POST /internal/v1/calls/{call_id}/session-claim` | 初始 Claim；同一 Call 只允许一次 | Adapter token |
| `POST /internal/v1/calls/{call_id}/session-events/{action}` | Agent 生命周期事件 | Agent token |
| `POST /internal/v1/calls/{call_id}/analysis` | Agent 分析回传：校验 claim_generation、按 analysis_id/version 幂等、原子 upsert；唤醒等待中的 contact.completed 投递合并分析；窗口已关闭仅保存并返回 `applied_to_webhook=false` | Agent token |
| `WS /internal/media/{call_id}` | FreeSWITCH 媒体 | Media Bearer Header，不接受 URL token |
| `POST /adminapi/v1/calls/{call_id}/review` | 实际 Admin review | Admin token + actor |
| `POST /internal/v1/calls/{call_id}/hangup` | 幂等挂断 | Adapter token |

不注册 `/openapi/`、`/console`、Robot 管理或控制面路由。

## 4. 拨号内部设计

### 4.1 最终栅栏

1. 按 `call_id` 获取进程内锁和发送上下文。
2. 检查当前 Call 仍为未授权 reserved。
3. 执行有界健康检查。
4. DAO 在同一事务中按 `scheduler_state → App → Task/Contact/Call` 的顺序加锁，校验 App 归属、启停、共享并发/CPM，以及版本、活动关系、任务状态、窗口、禁呼和既有容量/速率。`quota_mode=app` 不执行 Task 容量/CPM，但仍更新 `last_dispatched_at`；`task` 模式行为不变。
5. 写 `adapter_boot_id/dial_requested_at/dial_phase` 并提交。
6. 当前上下文从 NONE 改为 STARTED。
7. 仅该上下文调用一次 originate。

重复 dispatch 使用现有上下文和数据库事实幂等处理。上下文保留当前进程的重复响应语义；不得为清理内存擅自改变 `already_started` 等响应。

### 4.2 授权未知与恢复

- 提交失败且确定未授权时，释放预留并重新排队；任务已取消则由共享 UseCase 终态化。所有未授权 failover child 都按系统重排处理，进程崩溃后的过期恢复也不消耗业务重试。
- App 容量/速率拒绝分别为 `APP_CAPACITY_EXCEEDED/APP_RATE_LIMITED`，内部接口均返回结构化 429；控制面 DispatchClient 保留该错误码。
- 提交结果未知时重新读取，不直接重发。
- originate 失败、超时或进程崩溃不自动补发。
- 无通道不能单独证明未拨号；进入 checking/unknown 核查。

### 4.3 Cell、owner 与事件基础（2026-12-11）

- `FASTCALL_CELL_ID` 使用稳定小写标识，每个 Cell 始终只有一个 FreeSWITCH 和一个 Adapter；K8s 通过 StatefulSet 扩展多个相互独立的 Cell，而不是让多个 Adapter 共用同一 FreeSWITCH。Adapter 启动读取 FreeSWITCH Core-UUID，注册 `adapter_cell` 的合法 dispatch 地址、容量、registration epoch 和 incarnation，并按独立周期任务心跳；registration 失租或 incarnation 改变会终止进程以便重建。incarnation 改变时，注册后以不带 Cell 行锁的独立事务将旧实例的已授权活动 Call 按 `FREESWITCH_RESTARTED` 收口且不自动重试/failover，同时吸收遗留 `observed` 事件；originate 前后均复核注册和 Core-UUID，命令发出后失租会尽力停止通道并进入 checking，尚未发出时以 `ADAPTER_CELL_LOST` 失败且不伪装成结果未知。
- 新 Call 持久化 `cell_id/freeswitch_instance_id`。dispatch、hangup、review 和持久化挂断均按 Cell 路由或过滤；错误 Cell/incarnation 在状态写入和 ESL 副作用前返回 `409 CALL_CELL_MISMATCH`。
- 初始授权写 `adapter_owner_epoch=1`、owner lease 和 originate deadline；ESL originate 前复核 Cell+incarnation+boot+epoch+lease。续租只更新 lease，不增加业务 `state_version`；adopt/takeover/renew、恢复扫描和事件泵均限制在当前 Cell/incarnation。
- FreeSWITCH 原始事件先写 `observed`，当前 owner 应用后在同一事务标 `processed`；非 owner 只保留事实。应用失败保留 `observed` 并由不超过 1 秒的 owner 事件泵重试，最多 10 次后进入 `dead` 并告警；通用 EventWorker 不领取这些状态。Cell 级 Trunk 状态和多 Cell 选路已实现，并已通过 VPS K3s 双 Cell 真实并发分流、在途 drain/滚动发布/缩容，以及授权前、授权后、originate 中、ringing、answered、talking 的故障矩阵。其他 Cell 只承接新 Call，不接管旧媒体；旧 FreeSWITCH incarnation 的 Call 不被误恢复。多 Trunk failover、Webhook 实收、运营商计次对账、人工双向听音和长期容量/音频延迟仍未完成，不能据双 Cell 技术验收推导这些项目已通过。

## 5. Agent Session 与媒体

- `call_id` 同时用于 dispatch、Agent `callUUID`、Session registry 和 FreeSWITCH 关联。
- 同一 Call 只允许一次 Claim 和一个 Agent Session；第二次 Claim 返回 `SESSION_ALREADY_CLAIMED`，不得终止仍在运行的首个 Session。
- 任何代际的 `session.failed` 都阻止后续 Claim；新 Call 固定使用代际 1，不恢复旧 Call。
- attached 持久化并 ACK 后才初始化 Agent Pipeline；旧代际 ready 无效。
- Agent slot 在 Pipeline、Provider、媒体和清理结束后才释放；attached 等 ACK 时断线也由 Agent 的 `try/finally` 释放。
- Agent 连接失败、pre-ready/ready 后断线均终结当前 Call，不重建原 Session。先验证事件并持久化技术失败待停止意图，再停止旧 FreeSWITCH 通道；CHANNEL_DESTROY 沿用该技术结果，不得覆盖为 USER_HANGUP。CHANNEL_HANGUP_COMPLETE 只记录事实，不单独终态化、释放重试、更新技术故障计数或恢复探针；同一通道首个非空原始 cause/SIP 事实优先，后续 CHANNEL_DESTROY 只补齐空白字段且其原始事件仍独立留存；CHANNEL_DESTROY 或明确 `uuid_exists=false` 确认停止后才允许 RetryPolicy 释放 Contact。
- FreeSWITCH 媒体正常结束可能早于终端事件事务提交；Adapter 最多等待 5 秒让 Call 进入终态，不把这段正常收尾竞态误报为 Agent 故障。等待后仍未终结则保留活动事实并告警，由终端事件、看门狗和核查继续处理，不伪造 Provider 失败；Agent WebSocket 异常断连仍立即按技术失败处理。
- 停止失败时保持 Contact 活动关系并禁止并行重播；周期 reconciliation 根据持久化失败意图继续停止和终结当前 boot 或 ready 后的 Call。ESL `uuid_exists` 只接受明确 true/false，错误响应不能解释为通道已消失。
- Adapter 启动清理此前 boot 遗留的未 ready Session，以及已 ready 但 Agent WebSocket 已随旧进程消失的孤儿 Session；后者按 `AI_PROVIDER_FAILED` 停止旧通道，不继续保留 talking，也不重连或新建原 Agent。迟到、重复、非法代际事件不得先挂断健康通道，非法代际事件在媒体边界忽略并告警，不进入通用 `AI_PROVIDER_FAILED` 路径；终态事件幂等 ACK，不影响重播产生的新 Call。

媒体契约：signed PCM16 little-endian、单声道、8000Hz、320B/20ms 逻辑帧。FreeSWITCH→Adapter 使用 caller-only mono；双方队列最多 500ms。FreeSWITCH→Agent 队列溢出时丢最旧帧并记录指标；Agent 输出队列满时暂停读取并施加 WebSocket/TCP 背压，持续有成功输出就继续，连续 5 秒没有输出进展才以背压失败终止当前 Call。发送异常或通道结束仍按原路径退出。ready 前的音频只预缓冲，ready ACK 后先 answer 再释放。

## 6. 核查、review 与挂断

### 周期核查

`main.py` 周期执行通道恢复、核查过期、此前 boot 的未 ready/已 ready 孤儿 Session 终止和挂断对账，不恢复或重连原 Agent Session。单 Call 清理失败记录错误并保持不可重播；进程内长驻组件失败仍由入口监护并整体退出。

### Admin review

review 在 Adapter 中完成 gateway 检查、必要挂断、结果修订、事件和 Outbox。控制面代理不参与该事务。无 gateway 时不得释放活动 Call。

`unknown` 会保留 Contact 的活动 Call 关系并继续占用容量，任务却可能已 completed。后续需要可靠终态或 review 释放容量；挂断指令也只有观察到终态后才算 processed。进入 checking、成功恢复和核查超时分别记录 warning/info/error 日志；unknown 明确告警并要求带证据的人工 review，不自动重拨。

### 取消挂断

- 专用 `call.hangup_requested` 使用 `pending/retrying → processing → processed`。kill 后等待可靠通道终态事件，不因单次 `uuid_exists=false` 提前终结 Call；无法确认时保持活动关系和容量并告警，必要时由带证据的 Admin review 收口。
- 普通 EventWorker 显式排除该类型。
- 即时 `HangupCallUseCase` 对终态幂等返回，非终态必须有实际 `freeswitch_uuid`。
- 对账只有在 Call 进入 succeeded/failed/cancelled 后才标记 processed；发送 kill 不等于完成。
- 控制面或 Adapter 崩溃后由持久化指令和过期租约恢复，不重拨、不重复取消。
- **看门狗指令的状态栅栏（2026-11 起）**：调度器产生的 `call.hangup_requested:watchdog:{call_id}:{state_version}` 携带 `observed_status` 与 `expected_state_version`。对账执行前先 `calls.get_for_update` 持行锁，再核对当前状态/版本；若通话已推进（例如 ringing 恢复 talking）则标记 `stale` 并丢弃，不执行 `kill_channel`。行锁覆盖状态检查到实际挂断的竞态窗口；deadline/人工取消指令不带该字段，不做状态栅栏。

## 7. ESL 故障处理

- 命令的连接、写入和响应读取具有总超时。
- Timeout、Cancel、ESL 协议错误、OSError、EOF 和 ValueError 都关闭并清空连接。
- `close()` 先清空引用，`wait_closed()` 有 1 秒上限。
- 事件监听使用独立连接并在 `finally` 关闭。
- 不自动重试含义不明的 originate；后续命令才可安全使用新连接。

## 8. 配置、镜像与测试

- 使用 `FASTCALL_DATABASE_URL`（或通用 `DATABASE_URL`）、其他 `FASTCALL_*`、FreeSWITCH 和 Agent 地址配置；Agent 外部检查复用稳定的 `/state/up`，只证明进程可达，不要求 Agent 新增接口，也不替代 Agent DB/模型/Provider 验收。
- Settings 只校验 Admin/Adapter/Agent/Media 等自身凭据，不要求 Console 凭据；完整运行入口还要求加密/HMAC 的 key JSON 与 active 版本以及 `FREESWITCH_ESL_PASSWORD`。
- SIP 是唯一电话能力，`FASTCALL_SIP_ENABLED=false` 会拒绝启动。`APP_ENV=prod` 强制 `FREESWITCH_DIAL_MODE=gateway`。线路由 Console 登记入 DB，**DB 选路为唯一模式**（auto_routing 开关与 legacy 互斥分支已删除）；旧 `FREESWITCH_SIP_*`、`FASTCALL_SIP_INVENTORY_JSON`、`FASTCALL_SIP_CREDENTIALS_JSON` 不再使用。
- 生产 originate 始终使用 Call 固定 Trunk 对应的 `sofia/gateway/{gateway}/{callee}`，不执行 registration lookup，也不接受 user/loopback；授权前失败只释放事实，由 Scheduler 决定是否重选。非生产保留已注册 App 和显式 user 测试路由。
- 后台健康观测使用独立 ESL 连接，整体 ESL/模块故障不逐线计数。技术故障按 Call 去重，满足熔断条件后停止新授权；recovering 只允许 Scheduler CAS 占用一个探针，unknown 或过期 lease 不得促成重复放号。
- Cell 生命周期 drain 与人工 `admin_status` 分离。内部 drain/status 接口使用 Adapter token；Scheduler、readiness 和最终授权共同拒绝 lifecycle drain。新注册清理旧 lifecycle drain、保留人工状态，并撤销其他 boot 的活动 Call lease；事件与挂断路径增加当前注册 fencing。preStop 和正常 SIGTERM 最多等待 `FASTCALL_CELL_DRAIN_TIMEOUT_SECONDS=240`，超时不伪造通道终态。
- **TrunkProvisioner（每 Cell 单写者，2026-12 起）**：`main.py` 每 5 秒补建当前 Cell 缺失的健康行，再扫描 `apply_state != applied` 或 `applied_config_revision != config_revision` 的线路；读取 `sip_trunk_secret` 解密（AAD）→ 渲染唯一 gateway XML 模板 → 临时文件 fsync + 原子 rename 到本 Cell 配置卷（0640，chown 到目录属主，Adapter root 写入但 FreeSWITCH 降权用户可读）→ 已存在则 `killgw` → `rescan`（返回 `Reload XML [Success]\n+OK scan complete`，按包含 +OK 判定）→ `sofia status gateway` 验证 → 回写 applied。新文件写入、每个 ESL 命令和回写前均复核 Cell+incarnation+epoch；apply 使用含当前 `adapter_cell` 注册条件的 UPDATE，旧 writer 不能覆盖新注册的 pending。解密/渲染失败不删除旧文件，失败仅记 `apply_state=failed` + 脱敏错误码；Adapter 重启后自动收敛。Fastcall API 不写配置卷、不执行 ESL。
- Gateway 的 `proxy` 使用 `outbound_proxy`（无显式端口时补 `port`），缺省使用 `host:port`；`realm` 与 `from-domain` 分别使用 `auth_realm`、`from_domain`，各自缺省回退 `host`。因此固定代理只固定信令下一跳，不改变 Digest 鉴权或 From 身份。三个字段均为可空 Trunk 配置，变化走既有 config revision/pending/收敛栅栏，不引入供应商专用分支或全局 `disable-srv`。
- FreeSWITCH entrypoint 不再渲染或清空 Gateway，**零网关可冷启动**；新增/修改线路无需重启任何容器。
- Fast-Call 控制面只校验自身 SIP 能力，不读取 gateway/host 或 dial mode。
- readiness 检查共同依赖和 SIP。拨号授权额外要求 `apply_state=applied` 且双 revision 匹配（`ROUTE_CONFIG_STALE`），注册型 gateway 必须处于 `REGED`，IP-auth gateway 验证配置存在；SIP 故障返回 `SIP_UNAVAILABLE`，不得返回成功语义的 `not_authorized`。遗留 Mock origin 返回 `MOCK_CALL_DISABLED`，不发起拨号。
- `deploy/Dockerfile-fastcall-adapter` 只复制 `fastcall_adapter` 和 `fastcall_core`，入口为 `python -m fastcall_adapter.main`。
- Kubernetes Cell 清单位于 `deploy/k8s/cell-deploy.yaml`，由 `scripts/render_cell_deploy.py` 生成；每个 Pod 为 FreeSWITCH 原生 sidecar + 单 Adapter，使用稳定 Pod DNS、loopback ESL/媒体、preStop drain 和有序滚动更新。渲染必须提供每 Cell 一个 `FREESWITCH_EXTERNAL_IPS`；每 ordinal 的 LoadBalancer Service 固定选择 Pod，SIP/WSS/RTP 端口 1:1 映射。旧 Adapter Deployment 应先 drain 再删除，不能与 StatefulSet 同时运行。清单解析和本地测试不构成真实集群或公网 SIP/RTP 验收；已于 2026-12-11 使用 VPS K3s `v1.37.3+k3s1` 完成双 Cell 扩容/drain/滚动发布及真实 PSTN 技术验收，验收后恢复 Compose 电话服务。

主要测试位于 `tests/unit/fastcall_adapter/`，覆盖 dispatch、Session、媒体、ESL、核查、review、挂断、API 认证与 `test_trunk_provisioning.py`（渲染/原子写/失败保留/缺失凭据）。共享事务另由 core 测试、架构测试和模拟 e2e 保护。

修改 Adapter 时不得把控制面应用或专用 DAO 重新引入，也不得为“恢复”增加 originate 权限。

## 9. FreeSWITCH 媒体实现细节

### 9.1 通道变量与事件关联

originate 前设置：

```text
origination_uuid
fastcall_call_id
fastcall_task_id
fastcall_contact_id
send_silence_when_idle=-1
```

`send_silence_when_idle=-1` 让 `park()` 持续产生静音写帧，`mod_audio_stream` 再将其替换为 Agent 音频；它不会发送可听见的舒适噪声，也不修改模块源码。没有该写帧节拍时，模块可能保留播放缓冲但不产生 `chunk_played`。

事件可能早于 `bgapi` 响应，必须先按实际 Channel UUID 和 `origination_uuid` 关联，再校验 `fastcall_call_id`。只处理 Fast-Call originate 主通道，其他通道不得覆盖主通道或触发第二个 Agent Session。Job-UUID 只写入命令事件用于诊断。`CHANNEL_PROGRESS` 与 `CHANNEL_PROGRESS_MEDIA` 都推进 dialing → ringing；后者用于常见 Pre-Answer/早期媒体线路，并同样可作为恢复探针证据。

事件结果通过 `_handle_event_result` 执行后续动作：结果中没有真实 `call_id`（例如 duplicate 或 terminal_duplicate）时直接跳过，不得无条件索引。挂断清理只对已关联 Call 执行，重复 `CHANNEL_ANSWER` 不得重复启动媒体任务；正常接听和正常挂断仍按原路径处理。

### 9.2 接听后的顺序

1. 收到 `CHANNEL_ANSWER`，保存 `answered_at`。
2. 执行 Claim 并建立 Agent `/ws-v2`，发送 start。
3. 对实际通道设置 `STREAM_EXTRA_HEADERS`，其中仅包含媒体 Bearer Authorization；随后启动 `uuid_audio_stream`，URL 不携带 token，参数为 caller-only mono、8kHz 和 Call metadata。
4. FreeSWITCH 模块主动连接 Adapter；播放开关和缓冲区使用现有配置，metadata 带 Call、代际和方向。
5. ready 前 caller PCM 最多预缓冲 500ms，不发送给 Agent。
6. ready ACK 后先发送 `answer`，再发送预缓冲和实时 PCM。
7. 向模块发送二进制音频前发送 `{"type":"rawAudio","data":{"sampleRate":8000}}`。

媒体启动在 `uuid_audio_stream` 前执行 `uuid_preprocess {channel_uuid} r_echo_cancel={tail}`，由 FreeSWITCH SpeexDSP 清洗电话到 Agent 的 read 音频，并以 write 音频为参考。`FREESWITCH_ECHO_CANCEL_TAIL_SAMPLES` 默认 `1600`（8kHz 下 200ms），设为 `0` 可关闭；初始化失败会终止本次媒体启动，不静默回退到未消回声状态。该处理逐帧占用 FreeSWITCH CPU，不新增 Adapter PCM 队列或 Pipecat 缓冲；不同手机、运营商下的回声抑制、双人同时讲话和并发 CPU 开销仍需真实 PSTN 验收。

FreeSWITCH 负责 SIP codec 转码；模块与 Agent 内部处理其他采样率。Adapter 按字节流重组 320B 帧，不依赖 WebSocket 消息边界。

接听后 Adapter 通过 `uuid_record` 将通话 WAV 保存为 `/var/log/freeswitch/fastcall-{call_id}.wav`，使用现有 `freeswitch-logs` 卷持久化；镜像安装并加载 `mod_sndfile`，通道结束时由 FreeSWITCH 自动停止录音。通道标识沿用实际 `origination_uuid`（可为 `origin_<32位hex>`），不得按 RFC UUID 外形误拒绝。录音启动失败仅记录 warning，不阻断 Agent 或通话。当前不提供 Console 播放、下载或录音生命周期管理。

### 9.3 挂断与清理

- Agent `{"action":"hangup","data":{"code":480}}` 映射为实际 `freeswitch_uuid` 的 `uuid_kill`。
- 重复挂断和通道已结束按幂等处理。
- Agent 主动挂断后丢弃不可播放的尾部音频；完成事件能收到则处理并 ACK，但不把完成事件作为业务成功前置条件。
- 用户挂机后停止媒体、关闭 Agent 连接并等待完整清理；FreeSWITCH 终态到达后即可开始资源清理。

### 9.4 基础设施约束

统一 FreeSWITCH 镜像由 `deploy/freeswitch/Dockerfile` 构建，核心和 Sofia 来自 SignalWire 官方预编译包，固定 `mod-audio-stream` commit `a25fb1fe530ec6a612d321ff04f70be69b1a257c` 且不修改源码，部署需满足 AGPL-3.0 或商业许可。配置、日志、DB/state 和模块分别使用 `/etc/freeswitch`、`/var/log/freeswitch`、`/var/lib/freeswitch`、`/usr/lib/freeswitch/mod`。同一实例加载 Sofia 与常开 WSS 内部测试入口；Mock loopback 和 direct-playback 补丁已移除。

ESL 使用显式强密码和入站 ACL，默认仅允许 `127.0.0.1/32`；部署时必须改为 Adapter 所在地址，且不向宿主机发布 8021。Adapter 与 FreeSWITCH 共享网络命名空间仅属于旧 POC，不是统一镜像的默认拓扑。

## 10. 媒体启动参数补充

当前模块启动时设置 `STREAM_PLAYBACK=true` 和 `STREAM_BUFFER_SIZE=20`。metadata 包含 `call_id`、`claim_generation` 和 `direction`。这些参数应与现有 FreeSWITCH 配置保持一致，不得为目录或进程合并而随意修改。

Ready 看门狗在 ready 后不得结束正常媒体任务。等待 Session ACK 时仅解析文本 ACK，跳过二进制音频；完成事件丢失时仍按 FreeSWITCH 终态兜底。

## 11. 历史 Mock 数据兼容

Mock Call 运行功能、API、Console 页面、loopback 媒体和 direct-playback 补丁已移除。历史 `origin=mock_call` 记录及存量 `mock_browser_uuid` 字段保留只读兼容；启动时仍会取消旧的 Mock 草稿任务，Adapter 对遗留 Mock origin 明确拒绝拨号，避免误走正式线路。
