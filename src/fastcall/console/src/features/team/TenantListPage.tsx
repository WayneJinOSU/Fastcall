import { FormEvent, useEffect, useState } from 'react';
import { TenantItem, createTenant, listTenants, setTenantStatus } from './api';
import './team.css';

export default function TenantListPage({ onEnter }: { onEnter: (tenantId: string) => void }) {
  const [tenants, setTenants] = useState<TenantItem[]>([]);
  const [name, setName] = useState('');
  const [error, setError] = useState('');

  async function load() {
    try {
      setTenants((await listTenants()).items);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Tenant 加载失败');
    }
  }

  useEffect(() => { void load(); }, []);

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

  return <div className="page tenant-page">
    <section className="heading"><div><h1>Tenant 管理</h1><p className="description">创建团队并进入团队配置。Organization owner 不属于任何团队的普通成员。</p></div></section>
    {error && <div className="alert error" role="alert">{error}<button onClick={() => setError('')}>×</button></div>}
    <section className="panel tenant-panel"><div className="panel-head"><span className="panel-title">全部 Tenant</span><span className="count">{tenants.length}</span></div>
      <div className="tenant-action-card"><div className="tenant-action-head"><h3>创建 Tenant</h3><p>创建后进入详情，再配置成员和线路额度。</p></div><form className="tenant-form-grid two" onSubmit={event => void submit(event)}>
        <label className="tenant-field">团队名称<input aria-label="团队名称" placeholder="例如：催收一组" value={name} onChange={event => setName(event.target.value)} required /></label>
        <div className="tenant-form-actions"><button className="button primary">创建 Tenant</button></div>
      </form></div>
      {!tenants.length ? <div className="tenant-empty"><div className="tenant-empty-mark">T</div><h3>还没有 Tenant</h3><p>先创建一个团队，再添加成员和线路额度。</p></div> : <div className="table-scroll"><table className="data-table"><thead><tr><th>编码</th><th>名称</th><th>状态</th><th>操作</th></tr></thead><tbody>{tenants.map(tenant => <tr key={tenant.tenant_id}>
        <td>{tenant.code}</td><td>{tenant.name}</td><td>{tenant.status === 'active' ? '正常' : '已停用'}</td>
        <td><div className="card-actions">{tenant.status === 'active' && <button className="action" onClick={() => onEnter(tenant.tenant_id)}>进入</button>}<button className="action" onClick={() => void setTenantStatus(tenant, tenant.status === 'active' ? 'disabled' : 'active').then(load)}>{tenant.status === 'active' ? '停用' : '恢复'}</button></div></td>
      </tr>)}</tbody></table></div>}
    </section>
  </div>;
}
