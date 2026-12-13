import { FormEvent, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import Select from '../../components/ui/Select';
import Modal from '../../components/ui/Modal';
import Pagination from '../../components/ui/Pagination';
import { TrunkItem, TrunkBrowseResponse, browseTrunks, createTrunk, updateTrunk } from './api';
import './team.css';

type AuthMode = 'register' | 'ip' | 'digest';

const AUTH_OPTIONS: { value: AuthMode; label: string }[] = [
  { value: 'register', label: '账号密码注册（如 12voip）' },
  { value: 'ip', label: 'IP 白名单（无账号密码）' },
  { value: 'digest', label: '免注册 + 账号密码认证' },
];

const ADMIN_STATUS_LABELS: Record<string, string> = { enabled: '已启用', draining: '排空中', disabled: '已停用' };
const HEALTH_LABELS: Record<string, string> = { healthy: '健康', unhealthy: '异常', unknown: '未知' };
const REGISTRATION_LABELS: Record<string, string> = { reged: '已注册', registering: '注册中', failed: '注册失败', unreged: '未注册' };

interface FormState {
  authMode: AuthMode;
  code: string;
  displayName: string;
  host: string;
  username: string;
  password: string;
  prefix: string;
  capacity: number;
  cpm: number;
  port: number;
  transport: string;
  outboundProxy: string;
  authRealm: string;
  fromDomain: string;
  fromUser: string;
  plusReplacement: string;
  callerIdInFrom: boolean;
}

const EMPTY_FORM: FormState = {
  authMode: 'register', code: '', displayName: '', host: '', username: '', password: '',
  prefix: '', capacity: 2, cpm: 30, port: 5060, transport: 'udp',
  outboundProxy: '', authRealm: '', fromDomain: '', fromUser: '',
  plusReplacement: '', callerIdInFrom: false,
};

function formFromTrunk(trunk: TrunkItem): FormState {
  return {
    authMode: trunk.register ? 'register' : trunk.sip_username ? 'digest' : 'ip',
    code: trunk.code, displayName: trunk.display_name, host: trunk.host,
    username: trunk.sip_username, password: '', prefix: trunk.destination_prefix,
    capacity: trunk.max_concurrent_calls, cpm: trunk.calls_per_minute,
    port: trunk.port, transport: trunk.transport,
    outboundProxy: trunk.outbound_proxy || '', authRealm: trunk.auth_realm || '',
    fromDomain: trunk.from_domain || '', fromUser: trunk.from_user,
    plusReplacement: trunk.outbound_plus_replacement,
    callerIdInFrom: trunk.caller_id_in_from,
  };
}

function TrunkFields({ form, editing, onChange }: {
  form: FormState; editing: boolean;
  onChange: (patch: Partial<FormState>) => void;
}) {
  const withCredentials = form.authMode !== 'ip';
  return <>
    <label className="tenant-field">认证方式<Select ariaLabel="认证方式" value={form.authMode} onChange={value => onChange({ authMode: value as AuthMode })} options={AUTH_OPTIONS} /></label>
    {editing && <label className="tenant-field">线路 Code<input aria-label="线路 Code" value={form.code} disabled /></label>}
    <label className="tenant-field">显示名称<input aria-label="显示名称" placeholder="例如：12VoIP" value={form.displayName} onChange={event => onChange({ displayName: event.target.value })} /></label>
    <label className="tenant-field">SIP 主机<input aria-label="SIP 主机" placeholder="例如：sip.12voip.com" value={form.host} onChange={event => onChange({ host: event.target.value })} required /></label>
    {withCredentials && <>
      <label className="tenant-field">SIP 用户名<input aria-label="SIP 用户名" value={form.username} onChange={event => onChange({ username: event.target.value })} required /></label>
      <label className="tenant-field">SIP 密码<input aria-label="SIP 密码" type="password" autoComplete="new-password" placeholder={editing ? '留空则不修改' : ''} value={form.password} onChange={event => onChange({ password: event.target.value })} required={!editing} /></label>
    </>}
    <label className="tenant-field">目的前缀<input aria-label="目的前缀" placeholder="例如：86" value={form.prefix} onChange={event => onChange({ prefix: event.target.value })} required /></label>
    <label className="tenant-field">物理并发<input aria-label="物理并发" type="number" min="1" value={form.capacity} onChange={event => onChange({ capacity: Number(event.target.value) })} /></label>
    <label className="tenant-field">物理 CPM<input aria-label="物理 CPM" type="number" min="1" value={form.cpm} onChange={event => onChange({ cpm: Number(event.target.value) })} /></label>
    <details className="tenant-advanced"><summary>高级选项</summary><div className="tenant-form-grid two">
      <label className="tenant-field">SIP 端口<input aria-label="SIP 端口" type="number" min="1" max="65535" value={form.port} onChange={event => onChange({ port: Number(event.target.value) })} /></label>
      <label className="tenant-field">传输协议<Select ariaLabel="传输协议" value={form.transport} onChange={value => onChange({ transport: value })} options={[{ value: 'udp', label: 'UDP' }, { value: 'tcp', label: 'TCP' }]} /></label>
      <label className="tenant-field">固定信令代理（可空）<input aria-label="固定信令代理" placeholder="主机或 IP[:端口]；默认使用 SIP 主机" value={form.outboundProxy} onChange={event => onChange({ outboundProxy: event.target.value })} /></label>
      <label className="tenant-field">鉴权域（可空）<input aria-label="鉴权域" placeholder="默认使用 SIP 主机，如 sip.12voip.com" value={form.authRealm} onChange={event => onChange({ authRealm: event.target.value })} /></label>
      <label className="tenant-field">From 域（可空）<input aria-label="From 域" placeholder="默认使用 SIP 主机，不使用代理 IP" value={form.fromDomain} onChange={event => onChange({ fromDomain: event.target.value })} /></label>
      <label className="tenant-field">From 用户（可空）<input aria-label="From 用户" placeholder={form.authMode === 'register' ? '默认使用 SIP 用户名' : '按服务商要求填主叫号码'} value={form.fromUser} onChange={event => onChange({ fromUser: event.target.value })} /></label>
      <label className="tenant-field">+ 替换前缀（可空）<input aria-label="拨号加号替换" placeholder="如 00；仅拨号前替换" value={form.plusReplacement} onChange={event => onChange({ plusReplacement: event.target.value })} /></label>
      <label className="tenant-field tenant-checkbox"><input aria-label="主叫号码放入 From" type="checkbox" checked={form.callerIdInFrom} onChange={event => onChange({ callerIdInFrom: event.target.checked })} />主叫号码放入 From</label>
    </div></details>
  </>;
}

function payloadOf(form: FormState, editing: boolean) {
  const payload: Record<string, string | number | boolean> = {
    destination_prefix: form.prefix, max_concurrent_calls: form.capacity,
    calls_per_minute: form.cpm, host: form.host, port: form.port,
    transport: form.transport, register: form.authMode === 'register',
    outbound_proxy: form.outboundProxy, auth_realm: form.authRealm,
    from_domain: form.fromDomain,
    sip_username: form.authMode === 'ip' ? '' : form.username,
    from_user: form.fromUser, caller_id_in_from: form.callerIdInFrom,
    outbound_plus_replacement: form.plusReplacement,
  };
  if (!editing) {
    if (form.code) payload.code = form.code;
    payload.display_name = form.displayName || form.host;
  } else if (form.displayName) {
    payload.display_name = form.displayName;
  }
  if (form.authMode !== 'ip' && form.password) payload.password = form.password;
  return payload;
}

export default function TrunksPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [result, setResult] = useState<TrunkBrowseResponse | null>(null);
  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [editing, setEditing] = useState<TrunkItem | null>(null);
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [searchInput, setSearchInput] = useState(searchParams.get('search') || '');
  const [reload, setReload] = useState(0);
  const [previousCursors, setPreviousCursors] = useState<string[]>([]);
  const queryKey = searchParams.toString();
  const trunks = result?.items || [];
  const adminStatus = searchParams.get('admin_status') || 'all';
  const healthState = searchParams.get('health_state') || 'all';

  const urlSearch = searchParams.get('search') || '';
  useEffect(() => setSearchInput(urlSearch), [urlSearch]);

  useEffect(() => {
    const currentSearch = searchParams.get('search') || '';
    if (searchInput === currentSearch) return;
    const timer = window.setTimeout(() => changeFilters({ search: searchInput.trim() }), 300);
    return () => window.clearTimeout(timer);
  }, [searchInput, queryKey]);

  useEffect(() => {
    const controller = new AbortController();
    setResult(null);
    setError('');
    const values = Object.fromEntries(searchParams.entries());
    browseTrunks({ ...values, limit: 20 }, controller.signal)
      .then(setResult)
      .catch(err => {
        if (err.name !== 'AbortError') setError(err instanceof Error ? err.message : '线路加载失败');
      });
    return () => controller.abort();
  }, [queryKey, reload]);

  function changeFilters(values: Record<string, string>) {
    const next = new URLSearchParams(searchParams);
    next.delete('cursor');
    Object.entries(values).forEach(([key, value]) => value ? next.set(key, value) : next.delete(key));
    setPreviousCursors([]);
    setSearchParams(next);
  }

  function nextPage() {
    if (!result?.next_cursor) return;
    setPreviousCursors(stack => [...stack, searchParams.get('cursor') || '']);
    const next = new URLSearchParams(searchParams);
    next.set('cursor', result.next_cursor);
    setSearchParams(next);
  }

  function previousPage() {
    const target = previousCursors[previousCursors.length - 1];
    if (target === undefined) return;
    setPreviousCursors(stack => stack.slice(0, -1));
    const next = new URLSearchParams(searchParams);
    if (target) next.set('cursor', target); else next.delete('cursor');
    setSearchParams(next);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError('');
    try {
      await createTrunk(payloadOf(form, false));
      setForm(EMPTY_FORM);
      setReload(value => value + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : '登记线路失败');
    } finally {
      setSubmitting(false);
    }
  }

  async function submitEdit(event: FormEvent) {
    event.preventDefault();
    if (!editing) return;
    setSubmitting(true);
    setError('');
    try {
      await updateTrunk(editing.trunk_id, {
        ...payloadOf(form, true), expected_state_version: editing.state_version,
      });
      setEditing(null);
      setReload(value => value + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存线路失败');
    } finally {
      setSubmitting(false);
    }
  }

  async function changeStatus(trunk: TrunkItem, status: string) {
    setError('');
    try {
      await updateTrunk(trunk.trunk_id, { admin_status: status, expected_state_version: trunk.state_version });
      setReload(value => value + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : '状态变更失败');
    }
  }

  const currentPage = previousCursors.length + 1;
  const firstItem = trunks.length ? (currentPage - 1) * 20 + 1 : 0;
  const lastItem = firstItem ? firstItem + trunks.length - 1 : 0;
  const hasFilters = Boolean(searchParams.get('search') || searchParams.get('admin_status') || searchParams.get('health_state'));

  return <div className="page tenant-page trunks-page">
    <section className="heading"><div><div className="page-eyebrow">TELEPHONY INFRASTRUCTURE</div><h1>SIP 线路</h1><p>管理运营商接入、物理容量与配置发布状态。</p></div><div className="heading-actions"><input className="search-input" type="search" aria-label="搜索线路" placeholder="搜索名称、Code、主机或前缀" value={searchInput} onChange={event => setSearchInput(event.target.value)} /><Select ariaLabel="管理状态" value={adminStatus} onChange={value => changeFilters({ admin_status: value === 'all' ? '' : value })} options={[{ value: 'all', label: '全部管理状态' }, { value: 'enabled', label: '已启用' }, { value: 'draining', label: '排空中' }, { value: 'disabled', label: '已停用' }]} /><Select ariaLabel="健康状态" value={healthState} onChange={value => changeFilters({ health_state: value === 'all' ? '' : value })} options={[{ value: 'all', label: '全部健康状态' }, { value: 'healthy', label: '健康' }, { value: 'unhealthy', label: '异常' }, { value: 'unknown', label: '未知' }]} /></div></section>
    {error && <div className="alert error" role="alert">{error}<button onClick={() => setError('')}>×</button></div>}
    <section className="panel tenant-panel"><div className="panel-head"><span className="panel-title">物理线路</span><span className="count">{result?.total || 0}</span><span className="panel-note">按 Code 排序</span></div>
      {!trunks.length ? <div className="tenant-empty"><div className="tenant-empty-mark">SIP</div><h3>{hasFilters ? '没有匹配的 SIP 线路' : '还没有 SIP 线路'}</h3><p>{hasFilters ? '请调整搜索或筛选条件。' : '先登记物理线路和容量，再到 Tenant 详情中分配线路额度。'}</p></div> : <div className="table-scroll"><table className="data-table trunks-table"><thead><tr><th>线路</th><th>接入地址</th><th>前缀</th><th>并发</th><th>CPM</th><th>管理状态</th><th>配置发布</th><th>注册</th><th>健康</th><th>操作</th></tr></thead><tbody>{trunks.map(trunk => {
        const usedCapacity = trunk.allocated_concurrent_calls ?? 0;
        const usedCpm = trunk.allocated_calls_per_minute ?? 0;
        return <tr key={trunk.trunk_id}>
          <td><div className="trunk-name">{trunk.display_name}</div><div className="trunk-code mono" title={trunk.code}>{trunk.code}</div></td>
          <td><div className="trunk-host mono" title={`${trunk.host}:${trunk.port}`}>{trunk.host}<span>:{trunk.port}</span></div><span className="transport-badge">{trunk.transport.toUpperCase()}</span></td>
          <td><span className="prefix-badge mono">{trunk.destination_prefix}</span></td>
          <td><div className="trunk-quota">已分配 {usedCapacity} / {trunk.max_concurrent_calls}</div></td>
          <td><div className="trunk-quota">已分配 {usedCpm} / {trunk.calls_per_minute}</div></td>
          <td><span className={`trunk-status ${trunk.admin_status}`}><i />{ADMIN_STATUS_LABELS[trunk.admin_status] || trunk.admin_status}</span></td>
          <td>{trunk.apply_state === 'applied' ? <span className="release-state success"><i />已发布 <strong>r{trunk.applied_config_revision}</strong></span> : trunk.apply_state === 'failed' ? <div><span className="release-state failed"><i />发布失败</span><small className="trunk-error">{trunk.apply_error || '未知错误'}</small></div> : <span className="release-state pending"><i />待发布</span>}</td>
          <td>{trunk.register ? <span className={`registration-state ${trunk.registration_state}`}>{REGISTRATION_LABELS[trunk.registration_state] || trunk.registration_state}</span> : <span className="null-value">不适用</span>}</td>
          <td><span className={`trunk-health ${trunk.health_state}`}><i />{HEALTH_LABELS[trunk.health_state] || trunk.health_state}</span></td>
          <td><div className="card-actions trunk-actions"><button className="action trunk-edit-action" onClick={() => { setForm(formFromTrunk(trunk)); setEditing(trunk); }}>编辑</button>{trunk.admin_status !== 'enabled' && <button className="action" onClick={() => void changeStatus(trunk, 'enabled')}>启用</button>}{trunk.admin_status === 'enabled' && <button className="action" onClick={() => void changeStatus(trunk, 'draining')}>排空</button>}{trunk.admin_status !== 'disabled' && <button className="action trunk-disable-action" onClick={() => void changeStatus(trunk, 'disabled')}>停用</button>}</div></td>
        </tr>;
      })}</tbody></table></div>}
      {result && <Pagination note={`第 ${firstItem}–${lastItem} 条，共 ${result.total} 条 · 第 ${currentPage} 页`} hasPrevious={previousCursors.length > 0} hasNext={Boolean(result.next_cursor)} onPrevious={previousPage} onNext={nextPage} />}
    </section>
    <section className="panel trunk-create-panel"><div className="trunk-create-heading"><span className="trunk-create-icon"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 3v18M5 7l7-4 7 4-7 4-7-4ZM5 17l7-4 7 4-7 4-7-4Z" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"/></svg></span><div><h3>登记物理线路</h3><p>接入新的运营商线路，并设置可分配的物理容量。</p></div><span className="trunk-code-note">Code 自动生成</span></div><form className="trunk-create-form" onSubmit={event => void submit(event)}>
      <div className="tenant-form-grid three"><TrunkFields form={form} editing={false} onChange={patch => setForm(current => ({ ...current, ...patch }))} /></div>
      <div className="tenant-form-footer"><span className="description">保存后可在 Tenant 详情中分配线路额度。</span><button className="button primary" disabled={submitting}>{submitting ? '提交中…' : '登记线路'}</button></div>
    </form></section>
    {editing && <Modal titleId="edit-trunk-title" title={`编辑线路 ${editing.code}`} onClose={() => setEditing(null)} onSubmit={submitEdit}>
      <p className="modal-description">密码{editing.password_configured ? `已配置（${editing.password_set_at || '未知时间'}），留空则不修改` : '未配置'}。配置变更会自动下发 FreeSWITCH，无需重启。</p>
      <div className="tenant-form-grid two"><TrunkFields form={form} editing onChange={patch => setForm(current => ({ ...current, ...patch }))} /></div>
      <div className="modal-actions"><button type="button" className="button" onClick={() => setEditing(null)}>取消</button><button className="button primary" disabled={submitting}>{submitting ? '保存中…' : '保存并发布'}</button></div>
    </Modal>}
  </div>;
}
