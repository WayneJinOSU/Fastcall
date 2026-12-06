import { FormEvent, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import Select from '../../components/ui/Select';
import Pagination from '../../components/ui/Pagination';
import { TenantBrowseResponse, TenantItem, browseTenants, createTenant, setTenantStatus } from './api';
import './team.css';

export default function TenantListPage({ onEnter }: { onEnter: (tenantId: string) => void }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const [result, setResult] = useState<TenantBrowseResponse | null>(null);
  const [name, setName] = useState('');
  const [searchInput, setSearchInput] = useState(searchParams.get('search') || '');
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);
  const [previousCursors, setPreviousCursors] = useState<string[]>([]);
  const queryKey = searchParams.toString();
  const tenants = result?.items || [];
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
    setError('');
    const values = Object.fromEntries(searchParams.entries());
    browseTenants({ ...values, limit: 20 }, controller.signal)
      .then(setResult)
      .catch(err => {
        if (err.name !== 'AbortError') setError(err instanceof Error ? err.message : 'Tenant 加载失败');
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

  async function changeTenantStatus(tenant: TenantItem) {
    setError('');
    try {
      await setTenantStatus(tenant, tenant.status === 'active' ? 'disabled' : 'active');
      setReload(value => value + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Tenant 状态变更失败');
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError('');
    try {
      const tenant = await createTenant(name);
      setName('');
      onEnter(tenant.tenant_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : '创建失败');
    }
  }

  const currentPage = previousCursors.length + 1;
  const firstItem = tenants.length ? (currentPage - 1) * 20 + 1 : 0;
  const lastItem = firstItem ? firstItem + tenants.length - 1 : 0;

  return <div className="page tenant-page">
    <section className="heading"><div><h1>Tenant 管理</h1></div><div className="heading-actions"><input className="search-input" type="search" aria-label="搜索 Tenant" placeholder="搜索名称或 Code" value={searchInput} onChange={event => setSearchInput(event.target.value)} /><Select ariaLabel="Tenant 状态" value={status} onChange={value => changeFilters({ status: value === 'all' ? '' : value })} options={[{ value: 'all', label: '全部状态' }, { value: 'active', label: '正常' }, { value: 'disabled', label: '已停用' }]} /></div></section>
    {error && <div className="alert error" role="alert">{error}<button onClick={() => setError('')}>×</button></div>}
    <section className="panel tenant-panel"><div className="panel-head"><span className="panel-title">全部 Tenant</span><span className="count">{result?.total || 0}</span></div>
      <div className="tenant-action-card"><div className="tenant-action-head"><h3>创建 Tenant</h3></div><form className="tenant-form-grid two" onSubmit={event => void submit(event)}>
        <label className="tenant-field">团队名称<input aria-label="团队名称" placeholder="例如：催收一组" value={name} onChange={event => setName(event.target.value)} required /></label>
        <div className="tenant-form-actions"><button className="button primary">创建 Tenant</button></div>
      </form></div>
      {tenants.length === 0 ? <div className="tenant-empty"><div className="tenant-empty-mark">T</div><h3>没有匹配的 Tenant</h3><p>调整搜索条件，或先创建一个团队。</p></div> : <div className="table-scroll"><table className="data-table"><thead><tr><th>编码</th><th>名称</th><th>状态</th><th>操作</th></tr></thead><tbody>{tenants.map(tenant => <tr key={tenant.tenant_id}>
        <td>{tenant.code}</td><td>{tenant.name}</td><td>{tenant.status === 'active' ? '正常' : '已停用'}</td>
        <td><div className="card-actions">{tenant.status === 'active' && <button className="action" onClick={() => onEnter(tenant.tenant_id)}>进入</button>}<button className="action" onClick={() => void changeTenantStatus(tenant)}>{tenant.status === 'active' ? '停用' : '恢复'}</button></div></td>
      </tr>)}</tbody></table></div>}
      {result && <Pagination note={`第 ${firstItem}–${lastItem} 条，共 ${result.total} 条 · 第 ${currentPage} 页`} hasPrevious={previousCursors.length > 0} hasNext={Boolean(result.next_cursor)} onPrevious={previousPage} onNext={nextPage} />}
    </section>
  </div>;
}
