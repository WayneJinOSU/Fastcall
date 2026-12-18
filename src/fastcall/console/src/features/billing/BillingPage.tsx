import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import ErrorState from '../../components/ui/ErrorState';
import Pagination from '../../components/ui/Pagination';
import BillingAdminPanel from './BillingAdminPanel';
import {
  BillingCharge, BillingMargin, BillingRate, BillingSummary, TenantBillingConfig,
  getBillingCharges, getBillingMargin, getBillingRates, getBillingSummary, getTenantBilling,
} from './api';
import './billing.css';

function currentPeriod() {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`;
}

function money(minor: number | null, currency: string | null) {
  return minor === null ? '—' : `${currency || ''} ${(minor / 100).toFixed(2)}`;
}

function decimal(value: string | null, digits = 2) {
  return value === null ? '—' : Number(value).toFixed(digits);
}

function minutes(value: number | null) {
  return value === null ? '—' : value.toFixed(2);
}

const statusLabels: Record<string, string> = {
  priced: '已计费', fact_pending: '待核对', rate_required: '缺费率',
  in_progress: '进行中', exception: '异常', not_billable: '不计费',
};
const reasonLabels: Record<string, string> = {
  UNANSWERED: '未接听', COMMUNICATION_END_REQUIRED: '缺结束时间',
  ANSWER_FACT_REQUIRED: '缺接听事实', BILLING_RATE_REQUIRED: '缺适用费率',
  COMMUNICATION_FACT_CONFLICT: '通信事实冲突', COMMUNICATION_FACT_CHANGED: '通信事实变更',
};
const countryLabels: Record<string, string> = { US: '美国', MX: '墨西哥', CN: '中国' };
const numberTypeLabels = { any: '全部', landline: '固话', mobile: '手机' };
const costStatusLabels: Record<string, string> = {
  estimated: '含估算成本', reconciled: '已对账', incomplete: '成本不完整',
};

function countryLabel(value: string | null) {
  return value ? countryLabels[value] || value : '—';
}

function numberTypeLabel(value: BillingRate['number_type'] | BillingCharge['number_type']) {
  return value ? numberTypeLabels[value as keyof typeof numberTypeLabels] : '—';
}

export default function BillingPage({ role }: { role?: string }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const period = searchParams.get('period') || currentPeriod();
  const cursor = searchParams.get('cursor') || '';
  const beforeCursor = searchParams.get('before_cursor') || '';
  const requestedPage = Number(searchParams.get('page') || 1);
  const page = Number.isInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1;
  const limit = [20, 50, 100].includes(Number(searchParams.get('limit'))) ? Number(searchParams.get('limit')) : 20;
  const tab = searchParams.get('tab') === 'rates' ? 'rates' : 'charges';
  const [rates, setRates] = useState<BillingRate[]>([]);
  const [summary, setSummary] = useState<BillingSummary | null>(null);
  const [tenantConfig, setTenantConfig] = useState<TenantBillingConfig | null>(null);
  const [margin, setMargin] = useState<BillingMargin | null>(null);
  const [charges, setCharges] = useState<BillingCharge[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [previousCursor, setPreviousCursor] = useState<string | null>(null);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);
  const queryKey = searchParams.toString();

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    Promise.all([
      getBillingRates(controller.signal),
      getBillingSummary(period, controller.signal),
      getBillingCharges(period, cursor || undefined, beforeCursor || undefined, limit, controller.signal),
      role === 'owner' ? getBillingMargin(period, controller.signal) : Promise.resolve(null),
      role === 'owner' ? getTenantBilling(controller.signal) : Promise.resolve(null),
    ]).then(([rateResult, summaryResult, chargeResult, marginResult, tenantResult]) => {
      setRates(rateResult.items);
      setSummary(summaryResult);
      setCharges(chargeResult.items);
      setNextCursor(chargeResult.next_cursor);
      setPreviousCursor(chargeResult.previous_cursor);
      setTotal(chargeResult.total);
      setMargin(marginResult);
      setTenantConfig(tenantResult);
    }).catch(reason => {
      if (reason.name !== 'AbortError') setError(reason instanceof Error ? reason.message : '账单加载失败');
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [queryKey, reload]);

  function changePeriod(value: string) {
    const next = new URLSearchParams(searchParams);
    next.set('period', value);
    next.set('page', '1');
    next.delete('cursor');
    next.delete('before_cursor');
    setSearchParams(next);
  }

  function changeLimit(value: number) {
    const next = new URLSearchParams(searchParams);
    next.set('limit', String(value));
    next.set('page', '1');
    next.delete('cursor');
    next.delete('before_cursor');
    setSearchParams(next);
  }

  function changeTab(value: string) {
    const next = new URLSearchParams(searchParams);
    next.set('tab', value);
    setSearchParams(next);
  }

  function nextPage() {
    if (!nextCursor) return;
    const next = new URLSearchParams(searchParams);
    next.set('cursor', nextCursor);
    next.set('page', String(page + 1));
    next.delete('before_cursor');
    setSearchParams(next);
  }

  function previousPage() {
    if (!previousCursor) return;
    const next = new URLSearchParams(searchParams);
    next.delete('cursor');
    next.set('before_cursor', previousCursor);
    next.set('page', String(Math.max(1, page - 1)));
    setSearchParams(next);
  }

  const rangeStart = charges.length === 0 || total === 0 ? 0 : (page - 1) * limit + 1;
  const rangeEnd = Math.min(total, (page - 1) * limit + charges.length);

  return <div className="page billing-page">
    <div className="page-header">
      <div><span className="eyebrow">USAGE & BILLING</span><h1>费用账单</h1><p className="description">按实际通信时长和综合分钟售价计算。</p></div>
      <label className="billing-period">账期<input type="month" value={period} onChange={event => changePeriod(event.target.value)} /></label>
    </div>
    {error && <ErrorState message={error} />}
    <section className="billing-summary-grid">
      <div className="panel"><span>通信分钟</span><strong>{summary ? minutes(summary.billable_minutes) : '—'}</strong></div>
      <div className="panel"><span>客户费用</span><strong>{summary ? money(summary.amount_minor, summary.currency) : '—'}</strong></div>
      <div className="panel"><span>计费通话</span><strong>{summary?.charge_count ?? '—'}</strong></div>
      <div className="panel"><span>待核对 / 未定价</span><strong>{summary?.pending_count ?? '—'}</strong></div>
    </section>
    {role === 'owner' && margin && <section className="panel owner-margin-panel">
      <div className="section-heading"><div><h2>成本与毛利</h2><span>仅超级管理员可见 · {costStatusLabels[margin.cost_status] || margin.cost_status}</span></div></div>
      <div className="billing-summary-grid">
        <div><span>客户应收（折算 {margin.reporting_currency}）</span><strong>{margin.reporting_currency} {decimal(margin.customer_amount)}</strong></div>
        <div><span>线路成本（估算）</span><strong>{margin.reporting_currency} {decimal(margin.line_cost)}</strong></div>
        <div><span>AI 成本（估算）</span><strong>{margin.reporting_currency} {decimal(margin.ai_cost)}</strong></div>
        <div><span>毛利</span><strong>{margin.margin === null ? '暂不可计算' : `${margin.reporting_currency} ${decimal(margin.margin)}`}</strong></div>
      </div>
      {margin.missing_components.length > 0 && <p className="description">还有 {margin.missing_components.length} 项费用或成本待补齐，补齐后自动计算毛利。</p>}
    </section>}
    <div className="billing-tabs" role="tablist" aria-label="账单视图">
      <button role="tab" aria-selected={tab === 'charges'} className={tab === 'charges' ? 'active' : ''} onClick={() => changeTab('charges')}>费用明细</button>
      <button role="tab" aria-selected={tab === 'rates'} className={tab === 'rates' ? 'active' : ''} onClick={() => changeTab('rates')}>费率与配置</button>
    </div>
    <section className="panel" hidden={tab !== 'rates'}>
      <div className="section-heading"><h2>当前综合费率</h2><span>按国家、号码类型和特殊前缀区分</span></div>
      {rates.length === 0 ? <div className="inline-empty">当前账期没有生效费率。</div> : <div className="table-wrap"><table className="billing-table"><thead><tr><th>国家/地区</th><th>号码类型</th><th>目的地前缀</th><th className="number">综合分钟售价</th><th>生效时间</th></tr></thead><tbody>
        {rates.map(rate => <tr key={rate.rate_id}><td>{countryLabel(rate.country_code)}</td><td>{numberTypeLabel(rate.number_type)}</td><td><code>{rate.destination_prefix}</code></td><td className="number">{rate.currency} {rate.unit_price_per_minute}</td><td>{new Date(rate.effective_from).toLocaleDateString()}</td></tr>)}
      </tbody></table></div>}
      {role === 'owner' && tenantConfig && <BillingAdminPanel config={tenantConfig} rates={rates} onChanged={() => setReload(value => value + 1)} />}
    </section>
    <section className="panel" hidden={tab !== 'charges'}>
      <div className="section-heading"><h2>通话费用</h2><span>{loading ? '正在加载…' : `本页 ${charges.length} 条`}</span></div>
      {!loading && charges.length === 0 ? <div className="inline-empty">当前账期没有费用记录。</div> : <div className="table-wrap"><table className="billing-table"><thead><tr><th>Call</th><th>国家/类型</th><th className="number">通信秒数</th><th className="number">折合分钟</th><th className="number">分钟售价</th><th className="number">费用</th><th>状态</th></tr></thead><tbody>
        {charges.map(charge => <tr key={charge.call_id}><td><code title={charge.call_id}>{charge.call_id.slice(0, 18)}…</code></td><td>{charge.country_code ? `${countryLabel(charge.country_code)} / ${numberTypeLabel(charge.number_type)}` : '—'}</td><td className="number">{charge.billable_seconds ?? '—'}</td><td className="number">{minutes(charge.billable_minutes)}</td><td className="number">{charge.unit_price_per_minute || '—'}</td><td className="number">{money(charge.amount_minor, charge.currency)}</td><td><span className={`billing-status ${charge.status}`}>{statusLabels[charge.status] || charge.status}</span>{charge.reason_code && <small className="billing-reason">{reasonLabels[charge.reason_code] || charge.reason_code}</small>}</td></tr>)}
      </tbody></table></div>}
      <div className="billing-pagination">
        <Pagination hasPrevious={Boolean(previousCursor)} hasNext={Boolean(nextCursor)} onPrevious={previousPage} onNext={nextPage} note={`第 ${rangeStart}–${rangeEnd} 条，共 ${total} 条 · 第 ${page} 页`} />
        <label>每页<select value={limit} onChange={event => changeLimit(Number(event.target.value))}><option value={20}>20 条</option><option value={50}>50 条</option><option value={100}>100 条</option></select></label>
      </div>
    </section>
  </div>;
}
