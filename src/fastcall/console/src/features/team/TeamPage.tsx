import { FormEvent, useEffect, useRef, useState } from 'react';
import { ApiError } from '../../api/client';
import Select from '../../components/ui/Select';
import Modal from '../../components/ui/Modal';
import './team.css';
import {
  CredentialItem,
  GrantItem,
  TenantItem,
  TenantMember,
  TrunkItem,
  addMember,
  createCredential,
  createGrant,
  createTenantAccount,
  listCredentials,
  listMemberCandidates,
  listMembers,
  listTenantGrants,
  listTrunks,
  revealCredential,
  revokeCredential,
  rotateCredential,
  updateGrant,
} from './api';

const ROLE_OPTIONS = ['admin', 'operator', 'viewer'].map(value => ({ value, label: value }));

export default function TeamPage({ role, tenant }: { role?: string; tenant?: TenantItem }) {
  const [tab, setTab] = useState<'members' | 'credentials' | 'grants'>('members');
  const [members, setMembers] = useState<TenantMember[]>([]);
  const [candidates, setCandidates] = useState<TenantMember[]>([]);
  const [credentials, setCredentials] = useState<CredentialItem[]>([]);
  const [grants, setGrants] = useState<GrantItem[]>([]);
  const [trunks, setTrunks] = useState<TrunkItem[]>([]);
  const [error, setError] = useState('');
  const [candidateId, setCandidateId] = useState('');
  const [memberRole, setMemberRole] = useState('operator');
  const [email, setEmail] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [credentialName, setCredentialName] = useState('');
  const [copied, setCopied] = useState(false);
  const [secret, setSecret] = useState<{ title: string; detail: string; value: string } | null>(null);
  const [grantTrunk, setGrantTrunk] = useState('');
  const [grantCapacity, setGrantCapacity] = useState(5);
  const [grantCpm, setGrantCpm] = useState(30);
  const [editingGrant, setEditingGrant] = useState<GrantItem | null>(null);
  const [grantEditForm, setGrantEditForm] = useState({ capacity: 1, cpm: 1, status: 'enabled' });
  const [grantEditDirty, setGrantEditDirty] = useState({ capacity: false, cpm: false, status: false });
  const [grantSubmitting, setGrantSubmitting] = useState(false);
  const grantEditRequest = useRef(0);

  async function load() {
    try {
      const [memberPage, candidatePage, credentialPage, grantPage] = await Promise.all([
        listMembers(), listMemberCandidates(), listCredentials(), listTenantGrants(),
      ]);
      setMembers(memberPage.items);
      setCandidates(candidatePage.items);
      setCredentials(credentialPage.items);
      setGrants(grantPage.items);
      if (role === 'owner') setTrunks((await listTrunks()).items);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Tenant 数据加载失败');
    }
  }

  useEffect(() => {
    grantEditRequest.current += 1;
    setGrantSubmitting(false);
    setEditingGrant(null);
    void load();
  }, [role, tenant?.tenant_id]);

  async function submit(event: FormEvent, action: () => Promise<void>) {
    event.preventDefault();
    setError('');
    try {
      await action();
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : '操作失败');
    }
  }

  function editGrant(grant: GrantItem) {
    grantEditRequest.current += 1;
    setGrantSubmitting(false);
    setError('');
    setGrantEditDirty({ capacity: false, cpm: false, status: false });
    setGrantEditForm({
      capacity: grant.max_concurrent_calls,
      cpm: grant.calls_per_minute,
      status: grant.status,
    });
    setEditingGrant(grant);
  }

  function closeGrantEdit() {
    if (grantSubmitting) return;
    grantEditRequest.current += 1;
    setGrantSubmitting(false);
    setEditingGrant(null);
  }

  async function submitGrantEdit(event: FormEvent) {
    event.preventDefault();
    if (!editingGrant || !Object.values(grantEditDirty).some(Boolean)) return;
    const requestId = ++grantEditRequest.current;
    const grant = editingGrant;
    const changes: Record<string, string | number> = {};
    if (grantEditDirty.capacity) changes.max_concurrent_calls = grantEditForm.capacity;
    if (grantEditDirty.cpm) changes.calls_per_minute = grantEditForm.cpm;
    if (grantEditDirty.status) changes.status = grantEditForm.status;
    setGrantSubmitting(true);
    setError('');
    try {
      const updated = await updateGrant(grant.grant_id, {
        ...changes,
        expected_state_version: grant.state_version,
      });
      if (requestId !== grantEditRequest.current) return;
      setGrants(current => current.map(item => item.grant_id === updated.grant_id ? updated : item));
      setEditingGrant(null);
    } catch (err) {
      if (requestId !== grantEditRequest.current) return;
      if (err instanceof ApiError && err.code === 'STATE_VERSION_CONFLICT') {
        try {
          const page = await listTenantGrants();
          if (requestId !== grantEditRequest.current) return;
          const latest = page.items.find(item => item.grant_id === grant.grant_id);
          setGrants(page.items);
          if (!latest) {
            closeGrantEdit();
            setError('该线路额度已被删除');
            return;
          }
          setEditingGrant(latest);
          setError(`已加载最新版本：并发 ${latest.max_concurrent_calls}、CPM ${latest.calls_per_minute}、状态 ${latest.status}。你的修改仍保留，请确认后再次保存`);
        } catch {
          if (requestId === grantEditRequest.current) {
            setError('额度版本冲突，且最新额度加载失败，请关闭弹窗后重试');
          }
        }
      } else {
        setError(err instanceof Error ? err.message : '调整线路额度失败');
      }
    } finally {
      if (requestId === grantEditRequest.current) setGrantSubmitting(false);
    }
  }

  async function copyToken(credentialId: string) {
    setError('');
    setCopied(false);
    try {
      const result = await revealCredential(credentialId);
      await navigator.clipboard.writeText(result.token);
      setCopied(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : '复制 Token 失败');
    }
  }

  const primaryCredential = credentials.find(item => item.kind === 'tenant' && item.status === 'active');

  return <div className="page tenant-page">
    <section className="heading"><div className="tenant-title-block"><div className="tenant-title-mark">{tenant?.name.slice(0, 1).toUpperCase() || 'T'}</div><div><h1>{tenant?.name || '当前 Tenant'}</h1><div className="tenant-title-meta"><span>{tenant?.code}</span><span className={tenant?.status === 'active' ? 'tenant-status' : 'tenant-status disabled'}>{tenant?.status === 'active' ? '正常' : '已停用'}</span></div></div></div></section>
    <div className="tenant-tabs" role="tablist" aria-label="Tenant 配置">
      <button role="tab" aria-selected={tab === 'members'} className={tab === 'members' ? 'tenant-tab active' : 'tenant-tab'} onClick={() => setTab('members')}>成员</button>
      <button role="tab" aria-selected={tab === 'credentials'} className={tab === 'credentials' ? 'tenant-tab active' : 'tenant-tab'} onClick={() => setTab('credentials')}>API 凭据</button>
      <button role="tab" aria-selected={tab === 'grants'} className={tab === 'grants' ? 'tenant-tab active' : 'tenant-tab'} onClick={() => setTab('grants')}>线路额度</button>
    </div>
    {error && !editingGrant && <div className="alert error" role="alert">{error}<button onClick={() => setError('')}>×</button></div>}

    {tab === 'members' && <section className="panel tenant-panel"><div className="panel-head"><span className="panel-title">Tenant 成员</span><span className="count">{members.filter(member => member.status === 'active').length}</span></div>
      {!members.length ? <div className="tenant-empty"><div className="tenant-empty-mark">0</div><h3>还没有 Tenant 成员</h3><p>Organization owner 可以直接管理此 Tenant，但不会显示在普通成员列表中。请添加未分配账号，或新建账号并加入。</p></div> : <div className="table-scroll"><table className="data-table"><thead><tr><th>邮箱</th><th>显示名</th><th>角色</th><th>关系状态</th></tr></thead><tbody>{members.map(member => <tr key={member.user_id}><td>{member.email}</td><td>{member.display_name}</td><td>{member.role}</td><td>{member.status === 'active' ? '正常' : '已移出'}</td></tr>)}</tbody></table></div>}
      <div className="tenant-action-card"><div className="tenant-action-head"><h3>添加已有账号</h3></div><form className="tenant-form-grid three" onSubmit={event => void submit(event, async () => {
        const candidate = candidates.find(item => item.user_id === candidateId);
        if (!candidate) throw new Error('请选择未分配账号');
        await addMember(candidate.email, memberRole);
        setCandidateId('');
      })}><label className="tenant-field">未分配账号<Select ariaLabel="未分配账号" value={candidateId} onChange={setCandidateId} options={[{ value: '', label: '选择未分配账号' }, ...candidates.map(item => ({ value: item.user_id, label: `${item.display_name} · ${item.email}` }))]} /></label><label className="tenant-field">Tenant 角色<Select ariaLabel="团队角色" value={memberRole} onChange={setMemberRole} options={ROLE_OPTIONS} /></label><div className="tenant-form-actions"><button className="button primary">添加已有账号</button></div></form></div>
      {role === 'owner' && <div className="tenant-action-card"><div className="tenant-action-head"><h3>新建账号并加入</h3></div><form className="tenant-form-grid four" onSubmit={event => void submit(event, async () => {
        if (!tenant) throw new Error('Tenant 未加载');
        const result = await createTenantAccount(tenant.tenant_id, email, displayName, memberRole);
        setSecret({ title: '请保存密码', detail: '账号已创建并加入，初始密码仅显示这一次。', value: result.initial_password });
        setEmail('');
        setDisplayName('');
      })}><label className="tenant-field">账号邮箱<input aria-label="新账号邮箱" type="email" placeholder="name@example.com" value={email} onChange={event => setEmail(event.target.value)} required /></label><label className="tenant-field">显示名<input aria-label="新账号显示名" placeholder="成员姓名" value={displayName} onChange={event => setDisplayName(event.target.value)} required /></label><label className="tenant-field">Tenant 角色<Select ariaLabel="新账号角色" value={memberRole} onChange={setMemberRole} options={ROLE_OPTIONS} /></label><div className="tenant-form-actions"><button className="button primary">新建账号并加入</button></div></form></div>}
    </section>}

    {tab === 'credentials' && <section className="panel tenant-panel"><div className="panel-head"><span className="panel-title">主 API Token</span></div>
      {primaryCredential ? <div className="tenant-action-card"><div className="tenant-action-head"><h3>{primaryCredential.name}</h3><p className="mono">{primaryCredential.masked_value}</p></div><div className="card-actions"><button className="button" disabled={!primaryCredential.copyable} onClick={() => void copyToken(primaryCredential.credential_id)}>复制 Token</button><button className="button" onClick={() => void rotateCredential(primaryCredential.credential_id).then(result => { setSecret({ title: '请保存 Token', detail: '新 Token 已生成，旧 Token 已失效。', value: result.token }); return load(); })}>轮换</button><button className="button" onClick={() => void revokeCredential(primaryCredential.credential_id).then(load)}>撤销</button>{copied && <span className="description">已复制</span>}</div></div> : <div className="tenant-empty"><div className="tenant-empty-mark">API</div><h3>尚未签发主 Token</h3><p>为当前 Tenant 签发一个主 Token，需要更换时使用轮换。</p></div>}
      {!primaryCredential && <div className="tenant-action-card"><div className="tenant-action-head"><h3>签发主 Token</h3></div><form className="tenant-form-grid two" onSubmit={event => void submit(event, async () => {
        const result = await createCredential(credentialName);
        setSecret({ title: '请保存 Token', detail: '新 Token 已生成。', value: result.token });
        setCredentialName('');
      })}><label className="tenant-field">凭据名称<input aria-label="凭据名称" placeholder="例如：催收系统" value={credentialName} onChange={event => setCredentialName(event.target.value)} required={!primaryCredential} disabled={Boolean(primaryCredential)} /></label><div className="tenant-form-actions"><button className="button primary">签发 Token</button></div></form></div>}
    </section>}

    {tab === 'grants' && <section className="panel tenant-panel"><div className="panel-head"><span className="panel-title">Tenant 线路额度</span><span className="count">{grants.length}</span></div>
      {!grants.length ? <div className="tenant-empty"><div className="tenant-empty-mark">SIP</div><h3>还没有线路额度</h3><p>从 Organization 已有线路中为当前 Tenant 分配并发和 CPM 额度。</p></div> : <div className="table-scroll"><table className="data-table"><thead><tr><th>线路</th><th>并发额度</th><th>CPM 额度</th><th>状态</th>{role === 'owner' && <th>操作</th>}</tr></thead><tbody>{grants.map(grant => <tr key={grant.grant_id}><td>{trunks.find(trunk => trunk.trunk_id === grant.trunk_id)?.code || grant.trunk_id}</td><td>{grant.max_concurrent_calls}</td><td>{grant.calls_per_minute}</td><td>{grant.status}</td>{role === 'owner' && <td><button className="action" onClick={() => editGrant(grant)}>编辑额度</button></td>}</tr>)}</tbody></table></div>}
      {role === 'owner' && <div className="tenant-action-card"><div className="tenant-action-head"><h3>分配线路额度</h3></div><form className="tenant-form-grid four" onSubmit={event => void submit(event, async () => {
        if (!tenant) throw new Error('Tenant 未加载');
        await createGrant(grantTrunk, tenant.tenant_id, grantCapacity, grantCpm);
        setGrantTrunk('');
      })}><label className="tenant-field">选择线路<Select ariaLabel="授权线路" value={grantTrunk} onChange={setGrantTrunk} options={[{ value: '', label: '选择线路' }, ...trunks.map(trunk => ({ value: trunk.trunk_id, label: `${trunk.display_name} · ${trunk.destination_prefix}` }))]} /></label><label className="tenant-field">分配并发额度<input aria-label="分配并发额度" type="number" min="1" value={grantCapacity} onChange={event => setGrantCapacity(Number(event.target.value))} /></label><label className="tenant-field">分配 CPM 额度<input aria-label="分配 CPM 额度" type="number" min="1" value={grantCpm} onChange={event => setGrantCpm(Number(event.target.value))} /></label><div className="tenant-form-actions"><button className="button primary" disabled={!grantTrunk}>分配额度</button></div></form></div>}
    </section>}
    {editingGrant && <Modal titleId="edit-grant-title" title="调整线路额度" onClose={closeGrantEdit} onSubmit={submitGrantEdit} closeDisabled={grantSubmitting}>
      <p className="modal-description">线路：{trunks.find(trunk => trunk.trunk_id === editingGrant.trunk_id)?.code || editingGrant.trunk_id}。并发与 CPM 不能超过线路剩余可分配容量。</p>
      {error && <div className="alert error" role="alert">{error}</div>}
      <div className="tenant-form-grid three">
        <label className="tenant-field">并发额度<input aria-label="编辑并发额度" type="number" min="1" value={grantEditForm.capacity} onChange={event => { setGrantEditForm(current => ({ ...current, capacity: Number(event.target.value) })); setGrantEditDirty(current => ({ ...current, capacity: true })); }} required disabled={grantSubmitting} /></label>
        <label className="tenant-field">CPM 额度<input aria-label="编辑 CPM 额度" type="number" min="1" value={grantEditForm.cpm} onChange={event => { setGrantEditForm(current => ({ ...current, cpm: Number(event.target.value) })); setGrantEditDirty(current => ({ ...current, cpm: true })); }} required disabled={grantSubmitting} /></label>
        <label className="tenant-field">额度状态<Select ariaLabel="额度状态" value={grantEditForm.status} onChange={status => { setGrantEditForm(current => ({ ...current, status })); setGrantEditDirty(current => ({ ...current, status: true })); }} options={[{ value: 'enabled', label: '启用' }, { value: 'draining', label: '排空中' }, { value: 'disabled', label: '停用' }]} disabled={grantSubmitting} /></label>
      </div>
      <div className="modal-actions"><button type="button" className="button" onClick={closeGrantEdit} disabled={grantSubmitting}>取消</button><button className="button primary" disabled={grantSubmitting || !Object.values(grantEditDirty).some(Boolean)}>{grantSubmitting ? '保存中…' : '保存调整'}</button></div>
    </Modal>}
    {secret && <Modal titleId="tenant-secret-title" title={secret.title} onClose={() => setSecret(null)}><p className="modal-description">{secret.detail}</p><p><strong className="mono" style={{ fontSize: 18, userSelect: 'all' }}>{secret.value}</strong></p><p className="modal-description">此内容只显示这一次，请复制后妥善保存。</p><div className="modal-actions"><button className="button primary" onClick={() => { navigator.clipboard?.writeText(secret.value); }}>复制</button><button className="button" onClick={() => setSecret(null)}>关闭</button></div></Modal>}
  </div>;
}
