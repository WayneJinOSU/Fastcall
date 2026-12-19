import { FormEvent, useState } from 'react';
import {
  BillingRate, BillingRateInput, TenantBillingConfig, closeBillingRate,
  configureTenantBilling, createBillingRate,
} from './api';

function initialRate(config: TenantBillingConfig | null): BillingRateInput {
  return {
    country_code: 'MX', number_type: 'mobile', destination_prefix: '+52',
    currency: config?.currency || 'CNY', unit_price_per_minute: '0.300000',
    connection_fee: '0.000000', effective_from: new Date().toISOString(), effective_to: null,
  };
}

export default function BillingAdminPanel({ config, rates, onChanged }: {
  config: TenantBillingConfig | null;
  rates: BillingRate[];
  onChanged: () => void;
}) {
  const [enabled, setEnabled] = useState(config?.enabled || false);
  const [currency, setCurrency] = useState(config?.currency || 'CNY');
  const [rate, setRate] = useState<BillingRateInput>(() => initialRate(config));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  function update<K extends keyof BillingRateInput>(key: K, value: BillingRateInput[K]) {
    setRate(current => ({ ...current, [key]: value }));
  }

  async function saveConfig(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError('');
    setNotice('');
    try {
      await configureTenantBilling({ enabled, currency, timezone: 'Asia/Shanghai' });
      setNotice('计费设置已保存');
      onChanged();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '计费配置保存失败');
    } finally {
      setSaving(false);
    }
  }

  async function addRate(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError('');
    setNotice('');
    try {
      const created = await createBillingRate(rate);
      setEnabled(created.tenant_enabled);
      setNotice(created.tenant_enabled && !config?.enabled
        ? '国家费率已添加，当前 Tenant 计费已启用'
        : '国家费率已添加');
      onChanged();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '费率添加失败');
    } finally {
      setSaving(false);
    }
  }

  async function closeRate(item: BillingRate) {
    if (!window.confirm(`结束 ${item.country_code} ${item.destination_prefix} 的当前费率？`)) return;
    setSaving(true);
    setError('');
    try {
      await closeBillingRate(item.rate_id);
      onChanged();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '费率关闭失败');
    } finally {
      setSaving(false);
    }
  }

  return <section className="panel billing-admin-panel">
    <div className="panel-head"><span className="panel-title">销售费率设置</span><span className="count">按当前 Tenant 生效</span></div>
    <div className="billing-admin-content">
    {error && <div className="alert error" role="alert">{error}</div>}
    {notice && <div className="alert success">{notice}</div>}
    <form className="billing-config-form" onSubmit={saveConfig}>
      <label className="billing-enabled"><input type="checkbox" checked={enabled} onChange={event => setEnabled(event.target.checked)} />启用当前 Tenant 计费</label>
      <label>账单币种<select value={currency} onChange={event => { setCurrency(event.target.value); update('currency', event.target.value); }}>
        <option value="CNY">CNY</option><option value="USD">USD</option><option value="EUR">EUR</option>
      </select></label>
      <label>账期时区<input value="Asia/Shanghai" disabled /></label>
      <button className="button" disabled={saving}>保存计费设置</button>
    </form>
    <form className="billing-rate-form" onSubmit={addRate}>
      <label>国家代码<input aria-label="国家代码" required maxLength={2} value={rate.country_code} onChange={event => update('country_code', event.target.value.toUpperCase())} /></label>
      <label>号码类型<select value={rate.number_type} onChange={event => update('number_type', event.target.value as BillingRateInput['number_type'])}>
        <option value="any">全部</option><option value="landline">固话</option><option value="mobile">手机</option>
      </select></label>
      <label>目的地前缀<input aria-label="目的地前缀" required value={rate.destination_prefix} onChange={event => update('destination_prefix', event.target.value)} /></label>
      <label>分钟售价<input aria-label="分钟售价" required type="number" min="0" step="0.000001" value={rate.unit_price_per_minute} onChange={event => update('unit_price_per_minute', event.target.value)} /></label>
      <label>每次接通费<input aria-label="每次接通费" type="number" min="0" step="0.000001" value={rate.connection_fee} onChange={event => update('connection_fee', event.target.value)} /></label>
      <label>生效时间<input aria-label="生效时间" type="datetime-local" value={rate.effective_from.slice(0, 16)} onChange={event => update('effective_from', new Date(event.target.value).toISOString())} /></label>
      <div className="billing-form-actions"><button className="button primary" disabled={saving}>添加费率</button></div>
    </form>
    {rates.length > 0 && <div className="table-scroll"><table className="data-table billing-table sales-rate-table"><thead><tr><th>国家</th><th>类型</th><th>前缀</th><th>分钟售价</th><th>接通费</th><th>操作</th></tr></thead><tbody>
      {rates.map(item => <tr key={item.rate_id}><td>{item.country_code}</td><td>{item.number_type}</td><td><code>{item.destination_prefix}</code></td><td>{item.currency} {item.unit_price_per_minute}</td><td>{item.currency} {item.connection_fee}</td><td><button type="button" className="button small" disabled={saving} onClick={() => void closeRate(item)}>结束</button></td></tr>)}
    </tbody></table></div>}
    </div>
  </section>;
}
