import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import EmptyState from '../../components/ui/EmptyState';
import ErrorState from '../../components/ui/ErrorState';
import Select from '../../components/ui/Select';
import DateTimeRangePicker, { AppliedDateRange } from '../agent-reports/DateTimeRangePicker';
import '../agent-reports/agent-reports.css';
import '../calls/calls.css';
import BillingAdminPanel from './BillingAdminPanel';
import LineEstimatePanel from './LineEstimatePanel';
import SupplierRatePanel from './SupplierRatePanel';
import {
  BillingCharge, BillingMargin, BillingRate, BillingSummary, TenantBillingConfig,
  getBillingCharges, getBillingMargin, getBillingRates, getBillingSummary, getTenantBilling,
} from './api';
import './billing.css';

function formatPeriod(date: Date) {
  return new Date(date.getTime() + 8 * 60 * 60 * 1000).toISOString().slice(0, 7);
}

function currentPeriod() {
  return formatPeriod(new Date());
}

function periodRange(value: string) {
  const period = /^\d{4}-(0[1-9]|1[0-2])$/.test(value) ? value : currentPeriod();
  const [year, month] = period.split('-').map(Number);
  const start = new Date(`${period}-01T00:00:00+08:00`);
  const monthEnd = new Date(Date.UTC(year, month, 1) - (8 * 60 + 1) * 60 * 1000);
  const end = new Date(Math.min(monthEnd.getTime(), Date.now()));
  return {
    startAt: start.toISOString(),
    endAt: (end > start ? end : new Date(start.getTime() + 60 * 60 * 1000)).toISOString(),
  };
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
  BILLING_NOT_STARTED: '未到计费开始时间', DIAL_NOT_AUTHORIZED: '未获拨号授权',
};
const countryLabels: Record<string, string> = { US: '美国', MX: '墨西哥', CN: '中国' };
const numberTypeLabels = { any: '全部', landline: '固话', mobile: '手机' };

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
  const requestedTab = searchParams.get('tab');
  const tab = requestedTab === 'rates' ? 'rates' : role === 'owner' && requestedTab === 'costs' ? 'costs' : role === 'owner' && requestedTab === 'estimates' ? 'estimates' : 'charges';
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

  function changeLimit(value: string) {
    const next = new URLSearchParams(searchParams);
    next.set('limit', value);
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
  const selectedRange = periodRange(period);
  const summaryItems = [
    { label: '通信分钟', value: summary ? minutes(summary.billable_minutes) : '—', caption: '按实际通信时长折合' },
    { label: '客户费用', value: summary ? money(summary.amount_minor, summary.currency) : '—', caption: `${period.replace('-', ' 年 ')} 月账期` },
    { label: '计费通话', value: summary?.charge_count ?? '—', caption: '含零费用通话' },
    { label: '待核对 / 未定价', value: summary?.pending_count ?? '—', caption: '补齐事实或费率后计费' },
  ];

  function applyPeriod(value: AppliedDateRange) {
    changePeriod(formatPeriod(new Date(value.start_at)));
  }

  return <div className="page billing-page">
    <section className="heading">
      <div><h1>费用账单</h1><p>按实际通信时长和综合分钟售价计算</p></div>
      <div className="heading-actions billing-period">
        <span>账期</span>
        <DateTimeRangePicker range="custom" startAt={selectedRange.startAt} endAt={selectedRange.endAt} onApply={applyPeriod} />
      </div>
    </section>
    {error && <ErrorState message={error} onRetry={() => setReload(value => value + 1)} />}
    <section className="agent-reports-stats-strip billing-summary">
      {summaryItems.map(item => <div className="agent-reports-stat" key={item.label}>
        <div className="agent-reports-stat-value">{item.value}</div>
        <div className="agent-reports-stat-label">{item.label}</div>
        <div className="agent-reports-stat-caption">{item.caption}</div>
      </div>)}
    </section>
    {role === 'owner' && margin && <section className="panel owner-margin-panel">
      <div className="panel-head"><span className="panel-title">成本与毛利</span></div>
      <div className="owner-margin-grid">
        <div><strong>{margin.reporting_currency} {decimal(margin.customer_amount)}</strong><span>客户应收（折算 {margin.reporting_currency}）</span></div>
        <div><strong>{margin.reporting_currency} {decimal(margin.line_cost)}</strong><span>线路成本（估算）</span></div>
        <div><strong>{margin.reporting_currency} {decimal(margin.ai_cost)}</strong><span>AI 成本（估算）</span></div>
        <div><strong>{margin.margin === null ? '暂不可计算' : `${margin.reporting_currency} ${decimal(margin.margin)}`}</strong><span>毛利</span></div>
      </div>
      {margin.missing_components.length > 0 && <p className="owner-margin-note">发现 {margin.missing_components.length} 项数据缺项，暂不计入，补齐后自动纳入。</p>}
    </section>}
    <div className="panel billing-view-tabs">
      <div className="record-switch" role="tablist" aria-label="账单视图">
        <button id="billing-charges-tab" role="tab" aria-controls="billing-charges-panel" aria-selected={tab === 'charges'} className={`record-chip ${tab === 'charges' ? 'active' : ''}`} onClick={() => changeTab('charges')}>费用明细</button>
        <button id="billing-rates-tab" role="tab" aria-controls="billing-rates-panel" aria-selected={tab === 'rates'} className={`record-chip ${tab === 'rates' ? 'active' : ''}`} onClick={() => changeTab('rates')}>{role === 'owner' ? '销售费率' : '综合费率'}</button>
        {role === 'owner' && <button id="billing-costs-tab" role="tab" aria-controls="billing-costs-panel" aria-selected={tab === 'costs'} className={`record-chip ${tab === 'costs' ? 'active' : ''}`} onClick={() => changeTab('costs')}>供应商成本费率</button>}
        {role === 'owner' && <button id="billing-estimates-tab" role="tab" aria-controls="billing-estimates-panel" aria-selected={tab === 'estimates'} className={`record-chip ${tab === 'estimates' ? 'active' : ''}`} onClick={() => changeTab('estimates')}>线路估算</button>}
      </div>
    </div>
    <section id="billing-rates-panel" role="tabpanel" aria-labelledby="billing-rates-tab" className="panel billing-list-panel" hidden={tab !== 'rates'}>
      <div className="panel-head"><span className="panel-title">当前综合费率</span><span className="count">按国家、号码类型和特殊前缀区分</span></div>
      {rates.length === 0 ? <EmptyState>当前账期没有生效费率</EmptyState> : <div className="table-scroll"><table className="data-table billing-table billing-rate-table"><thead><tr><th>国家/地区</th><th>号码类型</th><th>目的地前缀</th><th className="number">综合分钟售价</th><th>生效时间</th></tr></thead><tbody>
        {rates.map(rate => <tr key={rate.rate_id}><td>{countryLabel(rate.country_code)}</td><td>{numberTypeLabel(rate.number_type)}</td><td><span className="mono">{rate.destination_prefix}</span></td><td className="number">{rate.currency} {rate.unit_price_per_minute}</td><td>{new Date(rate.effective_from).toLocaleDateString()}</td></tr>)}
      </tbody></table></div>}
      {role === 'owner' && tenantConfig && <BillingAdminPanel config={tenantConfig} rates={rates} onChanged={() => setReload(value => value + 1)} />}
    </section>
    {role === 'owner' && <div id="billing-costs-panel" role="tabpanel" aria-labelledby="billing-costs-tab" hidden={tab !== 'costs'}><SupplierRatePanel onChanged={() => setReload(value => value + 1)} /></div>}
    {role === 'owner' && <div id="billing-estimates-panel" role="tabpanel" aria-labelledby="billing-estimates-tab" hidden={tab !== 'estimates'}><LineEstimatePanel period={period} onChanged={() => setReload(value => value + 1)} /></div>}
    <section id="billing-charges-panel" role="tabpanel" aria-labelledby="billing-charges-tab" className="panel billing-list-panel" hidden={tab !== 'charges'}>
      <div className="panel-head"><span className="panel-title">通话费用</span><span className="count">{loading ? '正在加载…' : `本页 ${charges.length} 条`}</span></div>
      {loading && charges.length === 0 ? <EmptyState>正在加载费用记录…</EmptyState> : charges.length === 0 ? <EmptyState>当前账期没有费用记录</EmptyState> : <div className="table-scroll"><table className="data-table call-history-table billing-table"><thead><tr><th>Call ID</th><th>国家 / 类型</th><th className="number">通信秒数</th><th className="number">折合分钟</th><th className="number">分钟售价</th><th className="number">费用</th><th>状态</th></tr></thead><tbody>
        {charges.map(charge => <tr key={charge.call_id}><td><Link className="link mono" title={charge.call_id} to={`/calls/${charge.call_id}`}>{charge.call_id}</Link></td><td>{charge.country_code ? `${countryLabel(charge.country_code)} · ${numberTypeLabel(charge.number_type)}` : '—'}</td><td className="number">{charge.billable_seconds ?? '—'}</td><td className="number">{minutes(charge.billable_minutes)}</td><td className="number">{charge.unit_price_per_minute || '—'}</td><td className="number">{money(charge.amount_minor, charge.currency)}</td><td><span className={`call-state billing-status ${charge.status}`}>{statusLabels[charge.status] || charge.status}</span>{charge.reason_code && <small>{reasonLabels[charge.reason_code] || charge.reason_code}</small>}</td></tr>)}
      </tbody></table></div>}
      <div className="call-pagination billing-pagination">
        <span>第 {rangeStart}–{rangeEnd} 条，共 {total} 条 · 第 {page} 页</span>
        <Select ariaLabel="每页" value={String(limit)} onChange={changeLimit} options={[{ value: '20', label: '每页 20 条' }, { value: '50', label: '每页 50 条' }, { value: '100', label: '每页 100 条' }]} />
        <button className="button" disabled={!previousCursor} onClick={previousPage}>上一页</button>
        <button className="button" disabled={!nextCursor} onClick={nextPage}>下一页</button>
      </div>
    </section>
  </div>;
}
