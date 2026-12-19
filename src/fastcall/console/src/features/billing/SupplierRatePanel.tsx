import { FormEvent, useEffect, useState } from 'react';
import EmptyState from '../../components/ui/EmptyState';
import ErrorState from '../../components/ui/ErrorState';
import Select from '../../components/ui/Select';
import DateTimePicker from '../agent-reports/DateTimePicker';
import { listTrunks, TrunkItem } from '../team/api';
import {
  SupplierCostRate, SupplierCostRateInput, closeSupplierCostRate,
  createSupplierCostRate, getSupplierCostRates,
} from './api';

function initialRate(trunkId: string): SupplierCostRateInput {
  return {
    trunk_id: trunkId, country_code: 'US', number_type: 'any', destination_prefix: '+1',
    currency: 'EUR', unit_cost_per_minute: '0.020000', connection_fee: '0.039000',
    minimum_billable_seconds: 60, billing_increment_seconds: 60,
    effective_from: new Date().toISOString(), effective_to: null,
  };
}

export default function SupplierRatePanel({ onChanged }: { onChanged: () => void }) {
  const [trunks, setTrunks] = useState<TrunkItem[]>([]);
  const [rates, setRates] = useState<SupplierCostRate[]>([]);
  const [rate, setRate] = useState<SupplierCostRateInput>(() => initialRate(''));
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  function load(signal?: AbortSignal) {
    setLoading(true);
    setError('');
    Promise.all([listTrunks(), getSupplierCostRates(signal)]).then(([trunkResult, rateResult]) => {
      setTrunks(trunkResult.items);
      setRates(rateResult.items);
      setRate(current => current.trunk_id ? current : initialRate(trunkResult.items[0]?.trunk_id || ''));
    }).catch(reason => {
      if (reason.name !== 'AbortError') setError(reason instanceof Error ? reason.message : '供应商成本费率加载失败');
    }).finally(() => setLoading(false));
  }

  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, []);

  function update<K extends keyof SupplierCostRateInput>(key: K, value: SupplierCostRateInput[K]) {
    setRate(current => ({ ...current, [key]: value }));
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!rate.trunk_id) {
      setError('请选择成本线路');
      return;
    }
    if (!rate.effective_from) {
      setError('请选择成本费率生效时间');
      return;
    }
    setSaving(true);
    setError('');
    setNotice('');
    try {
      await createSupplierCostRate(rate);
      setNotice('供应商成本费率已添加');
      load();
      onChanged();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '成本费率添加失败');
    } finally {
      setSaving(false);
    }
  }

  async function close(item: SupplierCostRate) {
    if (!window.confirm(`结束 ${item.country_code} ${item.destination_prefix} 的成本费率？`)) return;
    setSaving(true);
    setError('');
    try {
      await closeSupplierCostRate(item.rate_version_id);
      load();
      onChanged();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '成本费率关闭失败');
    } finally {
      setSaving(false);
    }
  }

  return <section className="panel billing-list-panel supplier-rate-panel">
    <div className="panel-head"><span className="panel-title">供应商成本费率</span><span className="count">按线路设置最低时长、计费步长与接通费</span></div>
    <div className="billing-admin-content">
      {error && <ErrorState message={error} />}
      {notice && <div className="alert success">{notice}</div>}
      <form className="billing-rate-form supplier-rate-form" onSubmit={submit}>
        <label>成本线路<Select ariaLabel="成本线路" placeholder="选择线路" value={rate.trunk_id} onChange={value => update('trunk_id', value)} options={trunks.map(trunk => ({ value: trunk.trunk_id, label: `${trunk.display_name} · ${trunk.code}` }))} /></label>
        <label>国家代码<input aria-label="成本国家代码" required maxLength={2} value={rate.country_code} onChange={event => update('country_code', event.target.value.toUpperCase())} /></label>
        <label>号码类型<Select ariaLabel="成本号码类型" value={rate.number_type} onChange={value => update('number_type', value as SupplierCostRateInput['number_type'])} options={[{ value: 'any', label: '全部' }, { value: 'landline', label: '固话' }, { value: 'mobile', label: '手机' }]} /></label>
        <label>目的地前缀<input aria-label="成本目的地前缀" required value={rate.destination_prefix} onChange={event => update('destination_prefix', event.target.value)} /></label>
        <label>每分钟成本<input aria-label="每分钟成本" required type="number" min="0" step="0.000001" value={rate.unit_cost_per_minute} onChange={event => update('unit_cost_per_minute', event.target.value)} /></label>
        <label>每次接通费<input aria-label="成本接通费" type="number" min="0" step="0.000001" value={rate.connection_fee} onChange={event => update('connection_fee', event.target.value)} /></label>
        <label>最低计费秒数<input aria-label="最低计费秒数" required type="number" min="0" step="1" value={rate.minimum_billable_seconds} onChange={event => update('minimum_billable_seconds', Number(event.target.value))} /></label>
        <label>计费步长（秒）<input aria-label="计费步长" required type="number" min="1" step="1" value={rate.billing_increment_seconds} onChange={event => update('billing_increment_seconds', Number(event.target.value))} /></label>
        <label>成本币种<Select ariaLabel="成本币种" value={rate.currency} onChange={value => update('currency', value)} options={['EUR', 'USD', 'CNY'].map(value => ({ value, label: value }))} /></label>
        <label>生效时间<DateTimePicker ariaLabel="成本生效时间" value={rate.effective_from} onChange={value => update('effective_from', value)} /></label>
        <button className="button primary" disabled={saving || !rate.trunk_id || !rate.effective_from}>添加成本费率</button>
      </form>
      {loading ? <EmptyState>正在加载成本费率…</EmptyState> : rates.length === 0 ? <EmptyState>尚未配置供应商成本费率</EmptyState> : <div className="table-scroll"><table className="data-table supplier-rate-table"><thead><tr><th>线路</th><th>国家 / 类型</th><th>前缀</th><th className="number">分钟成本</th><th className="number">接通费</th><th className="number">最低 / 步长</th><th>生效时间</th><th>操作</th></tr></thead><tbody>
        {rates.map(item => <tr key={item.rate_version_id}><td>{trunks.find(trunk => trunk.trunk_id === item.trunk_id)?.display_name || item.trunk_id}</td><td>{item.country_code} · {item.number_type}</td><td><span className="mono">{item.destination_prefix}</span></td><td className="number">{item.currency} {item.unit_cost_per_minute}</td><td className="number">{item.currency} {item.connection_fee}</td><td className="number">{item.minimum_billable_seconds} / {item.billing_increment_seconds} 秒</td><td>{new Date(item.effective_from).toLocaleDateString()}</td><td>{item.effective_to === null ? <button type="button" className="button small" disabled={saving} onClick={() => void close(item)}>结束</button> : new Date(item.effective_to).toLocaleDateString()}</td></tr>)}
      </tbody></table></div>}
    </div>
  </section>;
}
