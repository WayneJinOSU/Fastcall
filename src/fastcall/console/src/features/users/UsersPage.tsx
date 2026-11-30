import { FormEvent, useEffect, useState } from 'react';
import Select from '../../components/ui/Select';
import {
  ConsoleUser,
  changeUserRole,
  inviteUser,
  listUsers,
  resetUserPassword,
  setUserStatus,
} from './api';

const ROLE_LABELS: Record<string, string> = {
  owner: '管理员（owner）', admin: '业务管理（admin）', operator: '运营（operator）', viewer: '只读（viewer）',
};

export default function UsersPage() {
  const [users, setUsers] = useState<ConsoleUser[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [inviteOpen, setInviteOpen] = useState(false);
  const [email, setEmail] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [role, setRole] = useState('operator');
  const [submitting, setSubmitting] = useState(false);
  const [passwordResult, setPasswordResult] = useState<{ title: string; password: string } | null>(null);

  async function load() {
    setLoading(true);
    try {
      setUsers((await listUsers()).items);
    } catch (err) {
      setError(err instanceof Error ? err.message : '用户列表加载失败');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { void load(); }, []);

  async function submitInvite(event: FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError('');
    try {
      const result = await inviteUser(email, displayName, role);
      setInviteOpen(false);
      setEmail('');
      setDisplayName('');
      setRole('operator');
      setPasswordResult({ title: `已创建 ${result.user.display_name}，请把初始密码发给对方`, password: result.initial_password || '' });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : '邀请失败');
    } finally {
      setSubmitting(false);
    }
  }

  async function changeRole(user: ConsoleUser, nextRole: string) {
    try {
      await changeUserRole(user.user_id, nextRole);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : '角色变更失败');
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

  return <div className="page">
    <section className="heading"><div><h1>账号管理</h1><p className="description">管理控制台账号、角色与密码。仅管理员可见。</p></div><div className="heading-actions"><button className="button primary" onClick={() => setInviteOpen(true)}>＋ 邀请账号</button></div></section>
    {error && <div className="alert error" role="alert">{error}<button onClick={() => setError('')}>×</button></div>}
    <section className="panel">
      <div className="panel-head"><span className="panel-title">账号列表</span><span className="count">{users.length}</span></div>
      {loading ? <div className="empty-state">正在加载…</div> : <div className="table-scroll"><table className="data-table"><thead><tr><th>邮箱</th><th>显示名</th><th>角色</th><th>状态</th><th>操作</th></tr></thead><tbody>{users.map(user => <tr key={user.user_id}>
        <td>{user.email}</td>
        <td>{user.display_name}</td>
        <td><Select ariaLabel={`${user.email} 角色`} value={user.role} onChange={value => void changeRole(user, value)} options={Object.entries(ROLE_LABELS).map(([value, label]) => ({ value, label }))} /></td>
        <td><span className={user.status === 'active' ? 'status-enabled' : ''}>{user.status === 'active' ? '正常' : '已停用'}</span></td>
        <td><div className="card-actions"><button className="action" onClick={() => void toggleStatus(user)}>{user.status === 'active' ? '停用' : '启用'}</button><button className="action" onClick={() => void resetPassword(user)}>重置密码</button></div></td>
      </tr>)}</tbody></table></div>}
    </section>
    {inviteOpen && <div className="modal-overlay" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) setInviteOpen(false); }}><form className="modal" onSubmit={submitInvite}><div className="modal-head"><h2>邀请账号</h2><button type="button" className="icon-close" onClick={() => setInviteOpen(false)}>×</button></div><p className="modal-description">创建后系统生成初始密码，请通过可信渠道发给对方。</p>
      <label>邮箱<input aria-label="邮箱" type="email" value={email} onChange={event => setEmail(event.target.value)} required /></label>
      <label>显示名<input aria-label="显示名" value={displayName} onChange={event => setDisplayName(event.target.value)} required /></label>
      <label>角色<Select ariaLabel="角色" value={role} onChange={setRole} options={Object.entries(ROLE_LABELS).filter(([value]) => value !== 'owner').map(([value, label]) => ({ value, label }))} /></label>
      <div className="modal-actions"><button type="button" className="button" onClick={() => setInviteOpen(false)}>取消</button><button className="button primary" disabled={submitting}>{submitting ? '创建中…' : '创建账号'}</button></div>
    </form></div>}
    {passwordResult && <div className="modal-overlay" role="presentation"><div className="modal"><div className="modal-head"><h2>请保存密码</h2><button type="button" className="icon-close" onClick={() => setPasswordResult(null)}>×</button></div><p className="modal-description">{passwordResult.title}</p><p><strong className="mono" style={{ fontSize: 18, userSelect: 'all' }}>{passwordResult.password}</strong></p><p className="modal-description">此密码只显示这一次，请立即复制并通过可信渠道发送。重置后旧会话已全部失效。</p><div className="modal-actions"><button className="button primary" onClick={() => { navigator.clipboard?.writeText(passwordResult.password); }}>复制密码</button><button className="button" onClick={() => setPasswordResult(null)}>关闭</button></div></div></div>}
  </div>;
}
