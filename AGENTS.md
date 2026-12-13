# AGENTS.md — 仓库导航（人与 AI 共用）

> 本文件只做导航与约定，不复制设计正文。当前事实源是 `docs/modules/` 下四份维护文档；`docs/examples/` 为验收操作指南，`docs/images/` 为 README 配图。历史设计文档已删除。

## 阅读顺序

1. 先读对应模块分册，再读代码：
   - `docs/modules/FASTCALL.md`：控制面（FastAPI、Console BFF、多租户 RBAC、Scheduler、SIP 供应商管理、回调管理）。
   - `docs/modules/FASTCALL_ADAPTER.md`：电话运行面（拨号栅栏、ESL、TrunkProvisioner、Agent Session、媒体）。
   - `docs/modules/FASTCALL_CORE.md`：共享内核（状态机、事务用例、ORM/DAO/UOW、事件 fan-out）。
   - `docs/modules/COLLECTION_AGENT.md`：AI 语音 Agent（Pipecat bots、Provider、独立落库、分析回传）。
2. 一通电话主链路：`api/console|openapi/outbound.py` 创建任务 → `application/scheduler.py` 预留（默认 Cell + DB 选路）→ `CellAdapterRouter` 按 Call 路由 → `fastcall_adapter/application/dispatch.py` 授权 + originate → `telephony_events.py`/`call_events.py` 推进状态 → `fastcall_core/application/call_results.py` 终态 + `webhook_events.enqueue_event` fan-out → `fastcall/application/webhooks.py` Worker 投递。

## 边界硬约束

- 依赖方向：`fastcall` / `fastcall_adapter` → `fastcall_core`；core 不得 import 任何运行包或 `collection_agents`；adapter 不得 import 控制面。
- ESL 只有 Adapter 持有；控制面不写 FreeSWITCH 配置卷、不执行 originate。
- Agent 不操作外呼 Task/Contact/Call；分析经 Adapter `/internal/v1/calls/{id}/analysis` 回传。
- 事务：UOW 与全部 DAO 共享一个 Session；最外层用例提交；core 用例用 `commit=False` 嵌套。

## 术语表（同名不同物，勿混淆）

| 术语 | 含义 |
|---|---|
| Console「回调」/ webhook | 同一物：`webhook_endpoint`（地址）+ `webhook_delivery`（投递） |
| SIP provider | `sip_trunk.provider`，运营商标签（如 12voip） |
| Trunk | 受管线路（Console 配置，DB 为事实源） |
| Gateway | FreeSWITCH 内的 named gateway，由 Adapter 按 Trunk 渲染，`code` 对应 |
| AI Provider | Agent 的 STT/LLM/TTS 服务，与 SIP 供应商无关 |
| Tenant code / Trunk code | 均系统生成，不开放填写 |

## 测试与验证

- 后端：`venv/bin/python -m pytest tests/unit`（`fastcall/`、`fastcall_adapter/`、`fastcall_core/`、`architecture/` 按包对应；根级 `test_*.py` 多为 Agent 测试）。
- 前端：`cd src/fastcall/console && npx vitest run && npm run build`。
- Docker 部署：`docker compose -p fastcall --env-file deploy/.env.compose -f deploy/compose.yaml build|up`；FreeSWITCH 镜像构建需 `SIGNALWIRE_TOKEN`（见 `deploy/runtime/signalwire_token`）。Agent 独立部署使用 `deploy/collection-agent-compose.yaml`；VPS K3s 一键部署使用 `./scripts/bootstrap_k8s.sh`（复用同一 `.env.compose`），模板也可由 `scripts/render_collection_agent_deploy.py` 渲染，详见 `docs/modules/COLLECTION_AGENT.md`。
- dev 库升级：`deploy/mysql/*_upgrade.sql` 需手动执行；新库直接导入 `*_current_schema.sql`。

## 已知既有问题（勿误判为回归）

- `tests/unit/test_realtime_pre_session_audio.py` 的 pipecat `_observer` 失败为既有问题。
