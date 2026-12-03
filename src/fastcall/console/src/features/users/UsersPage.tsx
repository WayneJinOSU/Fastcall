import { FormEvent, useEffect, useState } from 'react';
import Select from '../../components/ui/Select';
import Modal from '../../components/ui/Modal';
import { ConsoleUser, createUser, listUsers, resetUserPassword, setUserStatus, transferMembership } from './api';
import { TenantItem, listTenants } from '../team/api';
import '../team/team.css';

export default function UsersPage() {
  const [users, setUsers] = useState<ConsoleUser[]>([]);
  const [tenants, setTenants] = useState<TenantItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [createOpen, setCreateOpen] = useState(false);
  const [email, setEmail] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [passwordResult, setPasswordResult] = useState<{ title: string; password: string } | null>(null);
  const [targets, setTargets] = useState<Record<string, string>>({});
  const [roles, setRoles] = useState<Record<string, string>>({});

  async function load() {
    setLoading(true);
    try {
      const [userPage, tenantPage] = await Promise.all([listUsers(), listTenants()]);
      setUsers(userPage.items);
      setTenants(tenantPage.items.filter(tenant => tenant.status === 'active'));
    } catch (err) {
      setError(err instanceof Error ? err.message : '用户列表加载失败');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { void load(); }, []);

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
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : '创建失败');
    } finally {
      setSubmitting(false);
    }
  }

  async function transfer(user: ConsoleUser) {
    const tenantId = targets[user.user_id];
    if (!tenantId) {
      setError('请选择目标 Tenant');
      return;
    }
    const targetTenant = tenants.find(tenant => tenant.tenant_id === tenantId);
    const role = roles[user.user_id] || user.membership?.role || 'operator';
    const source = user.membership?.name || '未分配';
    if (!window.confirm(`将 ${user.display_name} 从「${source}」转移到「${targetTenant?.name} / ${role}」？\nRobot、任务、API 凭据不会随账号转移，旧会话将失效，需要重新登录。`)) return;
    try {
      await transferMembership(user.user_id, tenantId, role);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : '账号转移失败');
    }
  }

  async function toggleStatus(user: ConsoleUser) {
    const next = user.status === 'active' ? 'disabled' : 'active';
    if (!window.confirm(`确认${next === 'disabled' ? '停用' : '启用'} ${user.display_name}？停用后其会话立即失效。`)) return;
    try {
      await setUserStatus(user.user_id, next);
      await load();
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

  return <div className="page tenant-page">
    <section className="heading"><div><h1>全局账号</h1><p className="description">普通账号最多属于一个 active Tenant。角色在分配或转移时确定，不再使用旧全局角色。</p></div><div className="heading-actions"><button className="button primary" onClick={() => setCreateOpen(true)}>＋ 创建账号</button></div></section>
    {error && <div className="alert error" role="alert">{error}<button onClick={() => setError('')}>×</button></div>}
    <section className="panel">
      <div className="panel-head"><span className="panel-title">账号列表</span><span className="count">{users.length}</span></div>
      {loading ? <div className="empty-state">正在加载…</div> : <div className="table-scroll"><table className="data-table users-table"><thead><tr><th>账号</th><th>Organization 权限</th><th>当前归属</th><th>状态</th><th>操作</th></tr></thead><tbody>{users.map(user => {
        const isOwner = user.organization_role === 'owner';
        return <tr key={user.user_id}>
          <td><div>{user.display_name}</div><div className="mono">{user.email}</div></td>
          <td>{isOwner ? 'Organization owner' : '普通'}</td>
          <td>{isOwner ? '不适用' : user.membership ? `${user.membership.name} / ${user.membership.role}` : '未分配'}</td>
          <td>{user.status === 'active' ? '正常' : '已停用'}</td>
          <td>{!isOwner && <div className="card-actions user-transfer"><Select ariaLabel={`${user.email} 目标 Tenant`} value={targets[user.user_id] || ''} onChange={value => setTargets(current => ({ ...current, [user.user_id]: value }))} options={[{ value: '', label: '选择 Tenant' }, ...tenants.map(tenant => ({ value: tenant.tenant_id, label: tenant.name }))]} /><Select ariaLabel={`${user.email} Tenant 角色`} value={roles[user.user_id] || user.membership?.role || 'operator'} onChange={value => setRoles(current => ({ ...current, [user.user_id]: value }))} options={['admin', 'operator', 'viewer'].map(value => ({ value, label: value }))} /><button className="action" onClick={() => void transfer(user)}>{user.membership ? '转移' : '分配'}</button></div>}<div className="card-actions user-lifecycle"><button className="action" onClick={() => void toggleStatus(user)}>{user.status === 'active' ? '停用' : '启用'}</button><button className="action" onClick={() => void resetPassword(user)}>重置密码</button></div></td>
        </tr>;
      })}</tbody></table></div>}
    </section>
    {createOpen && <Modal titleId="create-user-title" title="创建账号" onClose={() => setCreateOpen(false)} onSubmit={submitCreate}><p className="modal-description">只创建全局账号，不授予 Tenant 权限。请随后分配 Tenant。</p>
      <label>邮箱<input aria-label="邮箱" type="email" value={email} onChange={event => setEmail(event.target.value)} required /></label>
      <label>显示名<input aria-label="显示名" value={displayName} onChange={event => setDisplayName(event.target.value)} required /></label>
      <div className="modal-actions"><button type="button" className="button" onClick={() => setCreateOpen(false)}>取消</button><button className="button primary" disabled={submitting}>{submitting ? '创建中…' : '创建账号'}</button></div>
    </Modal>}
    {passwordResult && <Modal titleId="password-result-title" title="请保存密码" onClose={() => setPasswordResult(null)}><p className="modal-description">{passwordResult.title}</p><p><strong className="mono" style={{ fontSize: 18, userSelect: 'all' }}>{passwordResult.password}</strong></p><p className="modal-description">此密码只显示这一次。分配或转移账号后，旧会话将全部失效。</p><div className="modal-actions"><button className="button primary" onClick={() => { navigator.clipboard?.writeText(passwordResult.password); }}>复制密码</button><button className="button" onClick={() => setPasswordResult(null)}>关闭</button></div></Modal>}
  </div>;
}
