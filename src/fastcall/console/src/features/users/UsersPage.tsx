import { FormEvent, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import Select from '../../components/ui/Select';
import Modal from '../../components/ui/Modal';
import Pagination from '../../components/ui/Pagination';
import { ConsoleUser, ConsoleUserBrowseResponse, browseUsers, createUser, resetUserPassword, setUserStatus, transferMembership } from './api';
import { TenantItem, listTenants } from '../team/api';
import '../team/team.css';

export default function UsersPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [result, setResult] = useState<ConsoleUserBrowseResponse | null>(null);
  const [tenants, setTenants] = useState<TenantItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [searchInput, setSearchInput] = useState(searchParams.get('search') || '');
  const [createOpen, setCreateOpen] = useState(false);
  const [email, setEmail] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [passwordResult, setPasswordResult] = useState<{ title: string; password: string } | null>(null);
  const [assignUser, setAssignUser] = useState<ConsoleUser | null>(null);
  const [assignTenantId, setAssignTenantId] = useState('');
  const [assignRole, setAssignRole] = useState('operator');
  const [assigning, setAssigning] = useState(false);
  const [assignError, setAssignError] = useState('');
  const [reload, setReload] = useState(0);
  const [previousCursors, setPreviousCursors] = useState<string[]>([]);
  const queryKey = searchParams.toString();
  const users = result?.items || [];
  const status = searchParams.get('status') || 'all';

  useEffect(() => {
    listTenants()
      .then(page => setTenants(page.items.filter(tenant => tenant.status === 'active')))
      .catch(err => setError(err instanceof Error ? err.message : 'Tenant 加载失败'));
  }, []);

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
    browseUsers({ ...values, limit: 20 }, controller.signal)
      .then(setResult)
      .catch(err => {
        if (err.name !== 'AbortError') setError(err instanceof Error ? err.message : '用户列表加载失败');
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

  async function submitCreate(event: FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError('');
    try {
      const result = await createUser(email, displayName);
      setCreateOpen(false);
      setEmail('');
      setDisplayName('');
      setPasswordResult({ title: `已创建 ${result.user.display_name}，请分配 Tenant 后使用`, password: result.initial_password || '' });
      setReload(value => value + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : '创建失败');
    } finally {
      setSubmitting(false);
    }
  }

  function openAssign(user: ConsoleUser) {
    setAssignUser(user);
    setAssignTenantId('');
    setAssignRole(user.membership?.role || 'operator');
    setAssignError('');
  }

  async function submitAssign(event: FormEvent) {
    event.preventDefault();
    if (!assignUser) return;
    if (!assignTenantId) {
      setAssignError('请选择目标 Tenant');
      return;
    }
    setAssigning(true);
    setAssignError('');
    try {
      await transferMembership(assignUser.user_id, assignTenantId, assignRole);
      setAssignUser(null);
      setReload(value => value + 1);
    } catch (err) {
      setAssignError(err instanceof Error ? err.message : '账号分配失败');
    } finally {
      setAssigning(false);
    }
  }

  async function toggleStatus(user: ConsoleUser) {
    const next = user.status === 'active' ? 'disabled' : 'active';
    if (!window.confirm(`确认${next === 'disabled' ? '停用' : '启用'} ${user.display_name}？停用后其会话立即失效。`)) return;
    try {
      await setUserStatus(user.user_id, next);
      setReload(value => value + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : '状态变更失败');
    }
  }

  async function resetPassword(user: ConsoleUser) {
    if (!window.confirm(`确认为 ${user.display_name} 重置密码？旧会话将全部失效。`)) return;
    try {
      const result = await resetUserPassword(user.user_id);
      setPasswordResult({ title: `${user.display_name} 的新密码（仅显示这一次）`, password: result.new_password || '' });
    } catch (err) {
      setError(err instanceof Error ? err.message : '重置密码失败');
    }
  }

  const currentPage = previousCursors.length + 1;
  const firstItem = users.length ? (currentPage - 1) * 20 + 1 : 0;
  const lastItem = firstItem ? firstItem + users.length - 1 : 0;

  return <div className="page tenant-page">
    <section className="heading"><div><h1>全局账号</h1></div><div className="heading-actions"><input className="search-input" type="search" aria-label="搜索账号" placeholder="搜索邮箱或显示名" value={searchInput} onChange={event => setSearchInput(event.target.value)} /><Select ariaLabel="账号状态" value={status} onChange={value => changeFilters({ status: value === 'all' ? '' : value })} options={[{ value: 'all', label: '全部状态' }, { value: 'active', label: '正常' }, { value: 'disabled', label: '已停用' }]} /><button className="button primary" onClick={() => setCreateOpen(true)}>＋ 创建账号</button></div></section>
    {error && <div className="alert error" role="alert">{error}<button onClick={() => setError('')}>×</button></div>}
    <section className="panel">
      <div className="panel-head"><span className="panel-title">账号列表</span><span className="count">{result?.total || 0}</span></div>
      {loading ? <div className="empty-state">正在加载…</div> : users.length === 0 ? <div className="empty-state">暂无匹配的账号</div> : <div className="table-scroll"><table className="data-table users-table"><thead><tr><th>账号</th><th>Organization 权限</th><th>当前归属</th><th>状态</th><th>操作</th></tr></thead><tbody>{users.map(user => {
        const isOwner = user.organization_role === 'owner';
        return <tr key={user.user_id}>
          <td><div>{user.display_name}</div><div className="mono">{user.email}</div></td>
          <td>{isOwner ? 'Organization owner' : '普通'}</td>
          <td>{isOwner ? '不适用' : user.membership ? `${user.membership.name} / ${user.membership.role}` : '未分配'}</td>
          <td>{user.status === 'active' ? '正常' : '已停用'}</td>
          <td><div className="card-actions">{!isOwner && <button className="action" onClick={() => openAssign(user)}>{user.membership ? '转移' : '分配'}</button>}<button className="action" onClick={() => void toggleStatus(user)}>{user.status === 'active' ? '停用' : '启用'}</button><button className="action" onClick={() => void resetPassword(user)}>重置密码</button></div></td>
        </tr>;
      })}</tbody></table></div>}
      {!loading && <Pagination note={`第 ${firstItem}–${lastItem} 条，共 ${result?.total || 0} 条 · 第 ${currentPage} 页`} hasPrevious={previousCursors.length > 0} hasNext={Boolean(result?.next_cursor)} onPrevious={previousPage} onNext={nextPage} />}
    </section>
    {createOpen && <Modal titleId="create-user-title" title="创建账号" onClose={() => setCreateOpen(false)} onSubmit={submitCreate}><p className="modal-description">只创建全局账号，不授予 Tenant 权限。请随后分配 Tenant。</p>
      <label>邮箱<input aria-label="邮箱" type="email" value={email} onChange={event => setEmail(event.target.value)} required /></label>
      <label>显示名<input aria-label="显示名" value={displayName} onChange={event => setDisplayName(event.target.value)} required /></label>
      <div className="modal-actions"><button type="button" className="button" onClick={() => setCreateOpen(false)}>取消</button><button className="button primary" disabled={submitting}>{submitting ? '创建中…' : '创建账号'}</button></div>
    </Modal>}
    {assignUser && <Modal titleId="assign-user-title" title={assignUser.membership ? '转移 Tenant' : '分配 Tenant'} onClose={() => setAssignUser(null)} onSubmit={submitAssign}>
      <p className="modal-description">{assignUser.display_name}（{assignUser.email}）{assignUser.membership ? `当前归属：${assignUser.membership.name}` : '当前未分配'}</p>
      <label>目标 Tenant<Select ariaLabel="目标 Tenant" value={assignTenantId} onChange={setAssignTenantId} options={[{ value: '', label: '选择 Tenant' }, ...tenants.map(tenant => ({ value: tenant.tenant_id, label: tenant.name }))]} /></label>
      <label>Tenant 角色<Select ariaLabel="Tenant 角色" value={assignRole} onChange={setAssignRole} options={['admin', 'operator', 'viewer'].map(value => ({ value, label: value }))} /></label>
      <p className="modal-description">Robot、任务、API 凭据不会随账号转移；该账号的旧会话将失效，需要重新登录。</p>
      {assignError && <div className="alert error" role="alert">{assignError}</div>}
      <div className="modal-actions"><button type="button" className="button" onClick={() => setAssignUser(null)}>取消</button><button className="button primary" disabled={assigning}>{assigning ? '提交中…' : assignUser.membership ? '确认转移' : '确认分配'}</button></div>
    </Modal>}
    {passwordResult && <Modal titleId="password-result-title" title="请保存密码" onClose={() => setPasswordResult(null)}><p className="modal-description">{passwordResult.title}</p><p><strong className="mono" style={{ fontSize: 18, userSelect: 'all' }}>{passwordResult.password}</strong></p><p className="modal-description">此密码只显示这一次。分配或转移账号后，旧会话将全部失效。</p><div className="modal-actions"><button className="button primary" onClick={() => { navigator.clipboard?.writeText(passwordResult.password); }}>复制密码</button><button className="button" onClick={() => setPasswordResult(null)}>关闭</button></div></Modal>}
  </div>;
}
