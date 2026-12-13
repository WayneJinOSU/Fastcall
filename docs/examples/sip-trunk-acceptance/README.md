# 真实 SIP Trunk 验收

这份验收使用 Console 中已经登记并启用的供应商 Trunk。它不接受仅在本机注册的
SIP App 作为替代，也不把容器健康、端口开放或 WSS 注册当作供应商线路通过。

验收分两层：

1. **网络与媒体基线**：FreeSWITCH 直接经供应商 Gateway 呼叫测试号码，强制
   G.711，保持 5 分钟，记录双向 RTP 包计数和音频，然后由 FreeSWITCH 挂机。
2. **业务全链路**：同一号码再走普通 outbound task、Adapter 和 Collection
   Agent，确认 Agent Session ready、通话录音有声音并正常结束。

只有两层都通过、且测试人员实际确认双方听得清，才形成供应商线路的正式通过证据。

## 前置条件

- 供应商提供测试 Trunk、目标测试号码和主叫规则。
- 注册型 Trunk 必须显示 `REGED`；IP 白名单型则必须已向供应商登记服务器出口 IP。
- `FREESWITCH_EXTERNAL_IP` 必须与服务器真实公网出口地址一致。
- 云安全组和主机防火墙放行 SIP TCP/UDP 以及 `FREESWITCH_RTP_START_PORT` 到
  `FREESWITCH_RTP_END_PORT` 的 UDP。
- Console 中 Trunk 已为 `enabled`，其授权已分配给测试 Tenant。
- 完整业务链路需要至少一个已发布的 Robot。

业务脚本优先使用进程环境中显式设置的 `FASTCALL_OPENAPI_TOKEN`。未显式设置时，Compose 部署会自动读取 `tenant_default` 当前有效的数据库主 Token，`deploy/.env.compose` 中的 Token 只在容器或当前凭据不可用时作为后备，因此轮换主 Token 后无需同步修改环境文件。非默认 Tenant 验收必须显式提供该 Tenant 的主 Token。Token 不会写入验收报告。

先用外部服务核对公网出口地址：

```bash
curl -fsS https://api.ipify.org
```

将结果与 `deploy/.env.compose` 的 `FREESWITCH_EXTERNAL_IP` 比较。两者不同则先修
网络或配置；此时发出的 SDP 通常会把供应商引向不可达地址，后续测试必然出现单通。

## 先跑只读预检

`--target` 使用供应商给的测试号码，不要使用客户号码。预检不会拨号：

```bash
./scripts/sip_trunk_acceptance.py \
  --gateway PROVIDER_GATEWAY \
  --target +12025550123 \
  --auth-mode register
```

IP 白名单 Trunk 使用 `--auth-mode ip`。预检检查 FreeSWITCH、Gateway、
G.711 编解码、公网出口 IP，并把结果写入 `artifacts/sip-acceptance/`。

## 执行 5 分钟媒体基线

```bash
./scripts/sip_trunk_acceptance.py \
  --gateway PROVIDER_GATEWAY \
  --target +12025550123 \
  --auth-mode register \
  --codec PCMU \
  --application echo \
  --hold-seconds 300 \
  --operator-confirmed-two-way-audio \
  --execute
```

接通后安排测试人员持续说话并确认：

- 主叫听到被叫；
- 被叫听到主叫；
- 5 分钟内没有单通、无声、异常断线；
- 结束后供应商侧和 Fastcall 侧都看到正常挂机。

`echo` 让 FreeSWITCH 返回收到的音频，适合检查双向 RTP；当前保持窗口至少 300 秒。
脚本会从通道 SDP 中提取 `c=IN IP4/IP6` 并断言包含
`FREESWITCH_EXTERNAL_IP`，同时检查收发 RTP 包计数。通话文件保存在
`artifacts/sip-acceptance/baseline-audio.wav`。如果 SDP 地址错误或录音静音，
验收会失败。

## 执行 Adapter + Agent 全链路

媒体基线通过后，指定已发布 Robot：

```bash
./scripts/sip_trunk_acceptance.py \
  --gateway PROVIDER_GATEWAY \
  --target +12025550123 \
  --auth-mode register \
  --hold-seconds 300 \
  --application echo \
  --operator-confirmed-two-way-audio \
  --robot-code YOUR_PUBLISHED_ROBOT \
  --app-conversation-seconds 30 \
  --execute
```

如果有多个 Trunk 对同一号码前缀可用，可先从本次 Console Call 详情取得
`trunk_id`，再用 `--expected-trunk-id` 断言业务呼叫确实走了目标 Trunk。

最终判定：

| 判定 | 含义 |
|---|---|
| `ACCEPTED` | 5 分钟真实供应商基线、双向音频人工确认、Agent 全链路和挂机清理都通过 |
| `PRELIMINARY_PASS` | 技术门禁通过，但缺少 5 分钟保持、人工确认或 Agent 全链路 |
| `PREFLIGHT_ONLY` | 只完成只读准备检查，没有拨打真实线路 |
| `FAILED` | 任一技术门禁失败，需按报告和 FreeSWITCH 日志修复后重跑 |

报告只保存掩码号码和选定通道字段，不保存 Trunk 密码。音频文件可能包含对话内容，
不要提交仓库或对外共享。只有 `ACCEPTED` 才可以把真实运营商 SIP/RTP 从
`UNVERIFIED` 改为已验收。
