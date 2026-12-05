import { FormEvent, useEffect, useState } from 'react';
import Modal from '../../components/ui/Modal';
import {
  CallbackIssue,
  CallbackOverview,
  TestResult,
  addCallbackEndpoint,
  deleteCallbackEndpoint,
  getCallbackIssues,
  getCallbackOverview,
  rotateCallbackSecret,
  testCallbackEndpoint,
} from './api';
import './callbacks.css';

function issueHint(issue: CallbackIssue) {
  const status = issue.last_http_status;
  if (status === 401 || status === 403) return '请检查密钥版本、签名串拼接与验签方式';
  if (status === 404 || status === 405) return '请检查地址路径与是否只接受 POST';
  if (status !== null && status >= 300 && status < 400) return '不支持重定向，请填写最终地址';
  if (status === 429 || (status !== null && status >= 500)) return '接收端限流或暂不可用，系统会自动重试';
  return '请检查域名解析、证书、接收端网络与防火墙';
}

export default function CallbacksPage({ role }: { role?: string }) {
  const canWrite = role === 'owner' || role === 'admin';
  const [overview, setOverview] = useState<CallbackOverview | null>(null);
  const [issues, setIssues] = useState<CallbackIssue[]>([]);
  const [counts, setCounts] = useState({ failed: 0, retrying: 0 });
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');
  const [secret, setSecret] = useState('');
  const [testing, setTesting] = useState('');
  const [results, setResults] = useState<Record<string, TestResult>>({});

  async function load() {
    try {
      const [page, issuePage] = await Promise.all([getCallbackOverview(), getCallbackIssues()]);
      setOverview(page);
      setIssues(issuePage.items);
      setCounts({ failed: issuePage.failed, retrying: issuePage.retrying });
    } catch (err) {
      setError(err instanceof Error ? err.message : '回调配置加载失败');
    }
  }

  useEffect(() => { void load(); }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError('');
    try {
      await addCallbackEndpoint(url);
      setUrl('');
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : '添加地址失败');
    }
  }

  async function rotate() {
    if (!window.confirm('轮换后旧密钥立即失效，影响本 Tenant 全部地址。确认轮换？')) return;
    setError('');
    try {
      const result = await rotateCallbackSecret();
      setSecret(result.secret);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : '轮换密钥失败');
    }
  }

  async function test(endpointId: string) {
    setTesting(endpointId);
    setError('');
    try {
      const result = await testCallbackEndpoint(endpointId);
      setResults(current => ({ ...current, [endpointId]: result }));
    } catch (err) {
      setError(err instanceof Error ? err.message : '测试回调失败');
    } finally {
      setTesting('');
    }
  }

  return <div className="page tenant-page">
    <section className="heading"><div><h1>回调设置</h1></div></section>
    {error && <div className="alert error" role="alert">{error}<button onClick={() => setError('')}>×</button></div>}

    <section className="panel tenant-panel"><div className="panel-head"><span className="panel-title">签名密钥</span><span className="panel-note">所有地址共用</span></div>
      <div className="cb-secret-row">密钥：<strong>{overview?.secret.configured ? `已配置（${overview.secret.key_version}）` : '未配置'}</strong>
        {canWrite && <button className="button small" onClick={() => void rotate()}>{overview?.secret.configured ? '轮换密钥' : '生成密钥'}</button>}
      </div>
      <p className="cb-note">每次通话结果会向每个地址各推送一次，并使用这把密钥签名；轮换影响本 Tenant 全部地址。</p>
    </section>

    <section className="panel tenant-panel"><div className="panel-head"><span className="panel-title">回调地址</span><span className="count">{overview?.endpoints.length || 0}</span></div>
      {overview?.endpoints.map(endpoint => <div key={endpoint.endpoint_id}>
        <div className="cb-endpoint"><span className="cb-endpoint-url mono">{endpoint.url}</span>
          {canWrite && <button className="button small" disabled={testing === endpoint.endpoint_id} onClick={() => void test(endpoint.endpoint_id)}>{testing === endpoint.endpoint_id ? '测试中…' : '测试'}</button>}
          {canWrite && <button className="button small" onClick={() => { if (window.confirm('删除后该地址的待投递通知将取消。确认删除？')) void deleteCallbackEndpoint(endpoint.endpoint_id).then(load); }}>删除</button>}
        </div>
        {results[endpoint.endpoint_id] && <div className={results[endpoint.endpoint_id].error ? 'cb-test bad' : 'cb-test'}>
          {results[endpoint.endpoint_id].error
            ? `测试失败：${results[endpoint.endpoint_id].error}${results[endpoint.endpoint_id].http_status ? `（HTTP ${results[endpoint.endpoint_id].http_status}）` : ''}`
            : `测试已被接收端接受：HTTP ${results[endpoint.endpoint_id].http_status} · ${results[endpoint.endpoint_id].elapsed_ms} ms（2xx 仅表示接受请求，验签以接收端日志为准）`}
        </div>}
      </div>)}
      {canWrite && <form className="cb-add" onSubmit={event => void submit(event)}>
        <label className="tenant-field">添加地址（https）<input aria-label="回调地址" placeholder="https://你的系统.com/callback" value={url} onChange={event => setUrl(event.target.value)} required /></label>
        <div className="tenant-form-actions"><button className="button primary">添加</button></div>
      </form>}
    </section>

    <section className="panel tenant-panel"><div className="panel-head"><span className="panel-title">最近回调问题</span><span className="panel-note">最终失败 {counts.failed} · 待重试 {counts.retrying}</span></div>
      {!issues.length ? <div className="cb-empty">暂无失败或待重试的回调</div> : <div className="table-scroll"><table className="data-table"><thead><tr><th>事件</th><th>任务</th><th>回调地址</th><th>错误与排查提示</th><th>尝试</th><th>操作</th></tr></thead><tbody>
        {issues.map(issue => <tr key={issue.delivery_id}><td>{issue.event_type}</td><td>{issue.task_name}</td><td className="mono">{new URL(issue.endpoint_url).host}</td><td>{issue.last_error || `HTTP ${issue.last_http_status}`} · {issueHint(issue)}</td><td>{issue.attempt_count}</td><td><a className="link" href={`/tasks/${issue.task_id}?tab=webhooks`}>查看投递</a></td></tr>)}
      </tbody></table></div>}
    </section>

    <section className="panel tenant-panel"><div className="panel-head"><span className="panel-title">接入说明</span></div>
      <details className="cb-docs"><summary>协议 / 事件示例 / 验签代码 / 错误排查</summary>
        <p className="cb-label">每条通知带签名头；签名串为 timestamp + "." + event_id + "." + 原始请求体：</p>
        <pre className="cb-code">{`X-FastCall-Event-Type: contact.completed
X-FastCall-Event-Id: contact.completed:contact_xxx:1
X-FastCall-Timestamp: 1764800000
X-FastCall-Signature: sha256=9f2c…

{
  "event_type": "contact.completed",
  "task_id": "task_xxx",
  "customer_task_id": "你的任务编号",
  "customer_contact_id": "你的客户编号",
  "status": "succeeded",
  "result_code": "USER_HANGUP",
  "call_count": 1,
  "result_revision": 1,
  "finished_at": "2026-12-04T10:00:00Z",
  "analysis_status": "ready",
  "analysis": { "business_result": "PROMISE_TO_PAY", "summary": "客户承诺周五还款" }
}

analysis_status：not_applicable（未接听）/ ready（已含分析）/ timed_out（超时未等到分析）。
已接听的电话最多等待 60 秒分析；超时按无分析发送，不再补发。`}</pre>
        <p className="cb-label">Python 接收端验签：</p>
        <pre className="cb-code">{`import hmac, hashlib, os

secret = os.environ["FASTCALL_WEBHOOK_SECRET"]  # Console 生成，只显示一次
signed = f'{headers["X-FastCall-Timestamp"]}.{headers["X-FastCall-Event-Id"]}.' + raw_body.decode()
expected = "sha256=" + hmac.new(secret.encode(), signed.encode(), hashlib.sha256).hexdigest()
if not hmac.compare_digest(expected, headers["X-FastCall-Signature"]):
    return 401  # 验签失败，拒绝处理
# 尽快返回 2xx，业务处理放异步；按 Event ID 去重`}</pre>
        <p className="cb-label">常见错误排查：401/403 查密钥与验签；404/405 查地址路径；3xx 不支持重定向；429/5xx 接收端限流会自动重试；DNS/TLS/超时查网络与证书。</p>
      </details>
    </section>

    {secret && <Modal titleId="callback-secret-title" title="请保存密钥" onClose={() => setSecret('')}><p className="modal-description">密钥只显示这一次，请复制到接收端配置。</p><p><strong className="mono" style={{ fontSize: 18, userSelect: 'all' }}>{secret}</strong></p><div className="modal-actions"><button className="button primary" onClick={() => { navigator.clipboard?.writeText(secret); }}>复制密钥</button><button className="button" onClick={() => setSecret('')}>我已保存并关闭</button></div></Modal>}
  </div>;
}
