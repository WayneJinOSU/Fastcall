import { FormEvent, useEffect, useState } from 'react';
import { GrantItem, TrunkItem, createTrunk, listGrants, listTrunks, setTrunkStatus } from './api';
import './team.css';

export default function TrunksPage() {
  const [trunks, setTrunks] = useState<TrunkItem[]>([]);
  const [grants, setGrants] = useState<GrantItem[]>([]);
  const [code, setCode] = useState('');
  const [prefix, setPrefix] = useState('');
  const [capacity, setCapacity] = useState(10);
  const [cpm, setCpm] = useState(60);
  const [error, setError] = useState('');

  async function load() {
    try {
      const [trunkPage, grantPage] = await Promise.all([listTrunks(), listGrants()]);
      setTrunks(trunkPage.items);
      setGrants(grantPage.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : '线路加载失败');
    }
  }

  useEffect(() => { void load(); }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError('');
    try {
      await createTrunk({ code, display_name: code, destination_prefix: prefix, max_concurrent_calls: capacity, calls_per_minute: cpm });
      setCode('');
      setPrefix('');
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : '登记线路失败');
    }
  }

  return <div className="page tenant-page">
    <section className="heading"><div><h1>SIP 线路</h1><p className="description">管理 Organization 的物理线路。这里的容量是物理上限，不是某个 Tenant 的使用额度。</p></div></section>
    {error && <div className="alert error" role="alert">{error}<button onClick={() => setError('')}>×</button></div>}
    <section className="panel tenant-panel"><div className="panel-head"><span className="panel-title">物理线路</span><span className="count">{trunks.length}</span></div>
      {!trunks.length ? <div className="tenant-empty"><div className="tenant-empty-mark">SIP</div><h3>还没有 SIP 线路</h3><p>先登记物理线路和容量，再到 Tenant 详情中分配线路额度。</p></div> : <div className="table-scroll"><table className="data-table"><thead><tr><th>Code</th><th>前缀</th><th>并发容量</th><th>CPM 容量</th><th>健康</th><th>状态</th><th>操作</th></tr></thead><tbody>{trunks.map(trunk => {
        const allocated = grants.filter(grant => grant.trunk_id === trunk.trunk_id);
        const usedCapacity = allocated.reduce((sum, grant) => sum + grant.max_concurrent_calls, 0);
        const usedCpm = allocated.reduce((sum, grant) => sum + grant.calls_per_minute, 0);
        return <tr key={trunk.trunk_id}><td>{trunk.code}</td><td>{trunk.destination_prefix}</td><td>已分配 {usedCapacity} / {trunk.max_concurrent_calls}</td><td>已分配 {usedCpm} / {trunk.calls_per_minute}</td><td>{trunk.health_state}</td><td>{trunk.admin_status}</td><td><button className="action" onClick={() => void setTrunkStatus(trunk, trunk.admin_status === 'enabled' ? 'draining' : 'enabled').then(load)}>{trunk.admin_status === 'enabled' ? '排空' : '启用'}</button></td></tr>;
      })}</tbody></table></div>}
      <div className="tenant-action-card"><div className="tenant-action-head"><h3>登记物理线路</h3><p>线路创建后默认停用，确认 inventory 和健康状态后再启用。</p></div><form onSubmit={event => void submit(event)}>
        <div className="tenant-form-grid four">
          <label className="tenant-field">线路 Code<input aria-label="线路 Code" placeholder="例如：carrier-a" value={code} onChange={event => setCode(event.target.value)} required /></label>
          <label className="tenant-field">目的前缀<input aria-label="目的前缀" placeholder="例如：86" value={prefix} onChange={event => setPrefix(event.target.value)} required /></label>
          <label className="tenant-field">物理并发<input aria-label="物理并发" type="number" min="1" value={capacity} onChange={event => setCapacity(Number(event.target.value))} /></label>
          <label className="tenant-field">物理 CPM<input aria-label="物理 CPM" type="number" min="1" value={cpm} onChange={event => setCpm(Number(event.target.value))} /></label>
        </div>
        <div className="tenant-form-footer"><p className="description">Code 需与 FreeSWITCH Gateway 名称一致，创建后不可修改。</p><button className="button primary">登记线路</button></div>
      </form></div>
    </section>
  </div>;
}
