import { FormEvent, useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { RobotApp } from '../../api/types';
import Select from '../../components/ui/Select';
import Pagination from '../../components/ui/Pagination';
import { browseApps, createApp, duplicateApp, RobotAppBrowseResponse, setAppEnabled, updateAppQuota } from './api';

function shortId(value: string) {
  return `${value.slice(0, 12)}…`;
}

function formatTime(value: string) {
  return new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }).format(new Date(value));
}

export default function AppListPage() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [result, setResult] = useState<RobotAppBrowseResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [searchInput, setSearchInput] = useState(searchParams.get('search') || '');
  const [createOpen, setCreateOpen] = useState(false);
  const [name, setName] = useState('');
  const [quotaApp, setQuotaApp] = useState<RobotApp | null>(null);
  const [quotaCapacity, setQuotaCapacity] = useState(10);
  const [quotaCpm, setQuotaCpm] = useState(30);
  const [submitting, setSubmitting] = useState(false);
  const [reload, setReload] = useState(0);
  const [previousCursors, setPreviousCursors] = useState<string[]>([]);
  const queryKey = searchParams.toString();
  const apps = result?.items || [];
  const summary = result?.summary || { total: 0, enabled: 0, disabled: 0, unpublished: 0 };
  const status = searchParams.get('status') || 'all';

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
    setLoading(true);
    setError('');
    const values = Object.fromEntries(searchParams.entries());
    browseApps({ ...values, limit: 12 }, controller.signal)
      .then(setResult)
      .catch(err => {
        if (err.name !== 'AbortError') setError(err instanceof Error ? err.message : '应用加载失败');
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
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

  async function toggle(app: RobotApp) {
    const action = app.enabled ? '停用' : '启用';
    if (!window.confirm(`${action}“${app.name}”？${app.enabled ? '停用后新的 Resolve 将失败，进行中的通话不受影响。' : ''}`)) return;
    setSubmitting(true);
    try {
      await setAppEnabled(app.app_id, !app.enabled);
      setReload(value => value + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : `${action}失败`);
    } finally {
      setSubmitting(false);
    }
  }

  async function duplicate(app: RobotApp) {
    setSubmitting(true);
    setError('');
    try {
      const created = await duplicateApp(app.app_id);
      navigate(`/apps/${created.app_id}/edit`);
    } catch (err) {
      setError(err instanceof Error ? err.message : '复制应用失败');
    } finally {
      setSubmitting(false);
    }
  }

  function openQuota(app: RobotApp) {
    setQuotaApp(app);
    setQuotaCapacity(app.quota.max_concurrent_calls ?? 10);
    setQuotaCpm(app.quota.calls_per_minute ?? 30);
    setError('');
  }

  async function saveQuota(maxConcurrentCalls: number | null, callsPerMinute: number | null) {
    if (!quotaApp) return;
    setSubmitting(true);
    setError('');
    try {
      const updated = await updateAppQuota(
        quotaApp.app_id, maxConcurrentCalls, callsPerMinute, quotaApp.quota.quota_version,
      );
      setResult(current => current ? { ...current, items: current.items.map(item => item.app_id === updated.app_id ? updated : item) } : current);
      setQuotaApp(null);
    } catch (err) {
      if (err instanceof Error && 'status' in err && err.status === 409) {
        setReload(value => value + 1);
        setQuotaApp(null);
        setError('应用额度已被其他操作更新，已为你刷新');
      } else {
        setError(err instanceof Error ? err.message : '额度保存失败');
      }
    } finally {
      setSubmitting(false);
    }
  }

  async function submitCreate(event: FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError('');
    try {
      const app = await createApp(name);
      navigate(`/apps/${app.app_id}/edit`);
    } catch (err) {
      setError(err instanceof Error ? err.message : '创建失败');
    } finally {
      setSubmitting(false);
    }
  }

  const currentPage = previousCursors.length + 1;
  const firstItem = apps.length ? (currentPage - 1) * 12 + 1 : 0;
  const lastItem = firstItem ? firstItem + apps.length - 1 : 0;

  return (
    <div className="page apps-page">
      <section className="heading">
        <div><div className="page-eyebrow">VOICE INTELLIGENCE</div><h1>Robot 应用</h1><p>构建、发布并管理你的智能语音机器人。</p></div>
        <div className="heading-actions">
          <input className="search-input" type="search" aria-label="搜索应用" placeholder="搜索名称或 app_code" value={searchInput} onChange={event => setSearchInput(event.target.value)} />
          <Select ariaLabel="状态筛选" value={status} onChange={value => changeFilters({ status: value === 'all' ? '' : value })} options={[{ value: 'all', label: '全部状态' }, { value: 'enabled', label: '已启用' }, { value: 'disabled', label: '已停用' }, { value: 'unpublished', label: '未发布' }]} />
          <button className="button primary" onClick={() => setCreateOpen(true)}>＋ 新建应用</button>
        </div>
      </section>
      {error && <div className="alert error" role="alert">{error}<button onClick={() => setError('')}>×</button></div>}
      <section className="summary" aria-label="应用概览">
        <div><div className="summary-title">应用概览</div><div className="summary-caption">基于当前应用列表</div></div>
        <Metric value={summary.total} label="全部应用" />
        <Metric value={summary.enabled} label="已启用" tone="green" />
        <Metric value={summary.disabled} label="已停用" />
        <Metric value={summary.unpublished} label="未发布" tone="amber" />
      </section>
      <section>
        <div className="list-heading"><div className="list-title">全部应用<span className="list-count">{result?.total || 0}</span></div><div className="list-note">启停变更仅影响新的 Resolve 请求</div></div>
        {loading ? <div className="empty-state">正在加载应用…</div> : apps.length === 0 ? <div className="empty-state">暂无匹配的应用</div> : (
          <div className="app-grid">
            {apps.map(app => (
              <article className={`app-card ${app.enabled ? 'enabled' : 'disabled'} ${app.current_release ? '' : 'unpublished'}`} key={app.app_id}>
                <div className="card-heading"><span className="app-icon">{app.name.slice(0, 1).toUpperCase()}</span><div className="app-title"><div className="app-name">{app.name}</div><div className="app-code">{app.app_code}</div></div><span className={`release-badge ${app.current_release ? 'published' : ''}`}>{app.current_release ? '已发布' : '未发布'}</span></div>
                <div className="facts">
                  <div><div className="fact-label">Release</div><div className="fact-value">{app.current_release ? shortId(app.current_release.robot_app_version_id) : '暂无 Release'}</div></div>
                  <div><div className="fact-label">启停状态</div><div className="switch-wrap"><button className={`toggle ${app.enabled ? 'on' : ''}`} role="switch" aria-checked={app.enabled} aria-label={`${app.enabled ? '停用' : '启用'}${app.name}`} disabled={submitting} onClick={() => void toggle(app)} /><span className={app.enabled ? 'status-enabled' : ''}>{app.enabled ? '已启用' : '已停用'}</span></div></div>
                  <div><div className="fact-label">应用额度</div><div className="fact-value">{app.quota.max_concurrent_calls === null ? '未设置' : `${app.quota.max_concurrent_calls} 路 / ${app.quota.calls_per_minute} 次每分钟`}</div></div>
                  <div className="fact-time"><div className="fact-label">更新时间</div><div className="fact-value">{formatTime(app.updated_at)}</div></div>
                </div>
                <div className="card-footer"><div className="card-actions"><button className="action primary-link" onClick={() => navigate(`/apps/${app.app_id}/edit`)}>编辑配置<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="m9 5 7 7-7 7" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"/></svg></button><button className="action" aria-label={`额度管理 ${app.name}`} disabled={submitting} onClick={() => openQuota(app)}>额度</button><button className="action" aria-label={`复制应用 ${app.name}`} disabled={submitting} onClick={() => void duplicate(app)}>复制</button></div><span className="revision">草稿 r{app.draft_revision}</span></div>
              </article>
            ))}
          </div>
        )}
        {!loading && <Pagination note={`第 ${firstItem}–${lastItem} 条，共 ${result?.total || 0} 条 · 第 ${currentPage} 页`} hasPrevious={previousCursors.length > 0} hasNext={Boolean(result?.next_cursor)} onPrevious={previousPage} onNext={nextPage} />}
      </section>
      {quotaApp && <div className="modal-overlay" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) setQuotaApp(null); }}><form className="modal" onSubmit={event => { event.preventDefault(); void saveQuota(quotaCapacity, quotaCpm); }}><div className="modal-head"><h2>应用额度 · {quotaApp.name}</h2><button type="button" className="icon-close" onClick={() => setQuotaApp(null)}>×</button></div><p className="modal-description">该应用下所有运行中的任务共享这两项上限。当前活动 Call：{quotaApp.quota.active_call_count ?? '—'}。</p><label>最大同时通话数<input aria-label="最大同时通话数" type="number" min="1" max="10000" value={quotaCapacity} onChange={event => setQuotaCapacity(Number(event.target.value))} required /></label><label>每分钟最大拨号数<input aria-label="每分钟最大拨号数" type="number" min="1" max="10000" value={quotaCpm} onChange={event => setQuotaCpm(Number(event.target.value))} required /></label><div className="modal-actions">{quotaApp.quota.max_concurrent_calls !== null && <button type="button" className="button danger" disabled={submitting} onClick={() => { if (window.confirm('停用应用共享额度？各任务自身的额度仍会继续生效。')) void saveQuota(null, null); }}>停用应用额度</button>}<button type="button" className="button" onClick={() => setQuotaApp(null)}>取消</button><button className="button primary" disabled={submitting}>{submitting ? '保存中…' : '保存额度'}</button></div></form></div>}
      {createOpen && <div className="modal-overlay" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) setCreateOpen(false); }}><form className="modal" onSubmit={submitCreate}><div className="modal-head"><h2>新建应用</h2><button type="button" className="icon-close" onClick={() => setCreateOpen(false)}>×</button></div><p className="modal-description">只需填写名称，系统会自动生成稳定的应用代码。</p><label>应用名称<input value={name} onChange={event => setName(event.target.value)} placeholder="Standard English" required /></label><div className="modal-actions"><button type="button" className="button" onClick={() => setCreateOpen(false)}>取消</button><button className="button primary" disabled={submitting}>{submitting ? '创建中…' : '创建并编辑'}</button></div></form></div>}
    </div>
  );
}

function Metric({ value, label, tone = '' }: { value: number; label: string; tone?: string }) {
  return <div className="metric"><div className="metric-value">{value}</div><div className={`metric-label ${tone}`}>{label}</div></div>;
}
