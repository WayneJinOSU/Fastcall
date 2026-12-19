import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import BillingPage from './BillingPage';
import {
  createBillingRate, createSupplierCostRate, getBillingCharges, getBillingMargin,
  getBillingRates, getBillingSummary, getLineCostEstimates, getSupplierCostRates,
  getTenantBilling, recalculateLineCost,
} from './api';
import { listTrunks } from '../team/api';

vi.mock('../team/api', () => ({ listTrunks: vi.fn() }));

vi.mock('./api', () => ({
  getBillingRates: vi.fn(),
  getBillingCharges: vi.fn(),
  getBillingSummary: vi.fn(),
  getBillingMargin: vi.fn(),
  getTenantBilling: vi.fn(),
  createBillingRate: vi.fn(),
  closeBillingRate: vi.fn(),
  getSupplierCostRates: vi.fn(),
  createSupplierCostRate: vi.fn(),
  closeSupplierCostRate: vi.fn(),
  getLineCostEstimates: vi.fn(),
  recalculateLineCost: vi.fn(),
}));

describe('BillingPage', () => {
  beforeEach(() => {
    vi.mocked(getBillingRates).mockResolvedValue({ items: [{
      rate_id: 'rate-1', country_code: 'MX', number_type: 'mobile',
      destination_prefix: '+52', currency: 'CNY', unit_price_per_minute: '0.300000', connection_fee: '0.000000',
      effective_from: '2026-01-01T00:00:00Z', effective_to: null,
    }] });
    vi.mocked(getBillingSummary).mockResolvedValue({
      period: '2026-01', billable_seconds: 61, billable_minutes: 1.0166666667,
      amount_minor: 31, charge_count: 1, pending_count: 0, currency: 'CNY',
    });
    vi.mocked(getBillingCharges).mockResolvedValue({ items: [{
      call_id: 'call_12345678901234567890', billing_period: '2026-01', status: 'priced',
      reason_code: null, billable_seconds: 61, billable_minutes: 1.0166666667,
      country_code: 'MX', number_type: 'mobile', unit_price_per_minute: '0.300000',
      currency: 'CNY', amount_minor: 31,
    }], next_cursor: 'next-2', previous_cursor: 'prev-1', total: 188 });
    vi.mocked(getBillingMargin).mockResolvedValue({
      period: '2026-01', reporting_currency: 'CNY', customer_amount: '0.30',
      line_cost: '0.05', ai_cost: '0.02', margin: '0.23', estimated: true,
      missing_components: [], cost_status: 'estimated',
    });
    vi.mocked(getTenantBilling).mockResolvedValue({
      tenant_id: 'tenant_default', billing_started_at: '2026-01-01T00:00:00Z', currency: 'CNY',
      timezone: 'Asia/Shanghai',
    });
    vi.mocked(listTrunks).mockResolvedValue({ items: [] });
    vi.mocked(getSupplierCostRates).mockResolvedValue({ items: [] });
    vi.mocked(getLineCostEstimates).mockResolvedValue({ items: [{
      call_id: 'call_12345678901234567890', billing_period: '2026-01', trunk_id: 'trunk-1',
      status: 'estimated', reason_code: null, next_attempt_at: null,
      actual_seconds: 61, charged_seconds: 120, unit_cost_per_minute: '0.020000',
      connection_fee: '0.039000', currency: 'EUR', amount: '0.079000', revision: 1,
    }], total: 1, next_cursor: null });
  });

  it('shows country rates and customer charges without provider cost details', async () => {
    render(<MemoryRouter initialEntries={['/billing?period=2026-01']}><BillingPage /></MemoryRouter>);

    expect(await screen.findByText('第 1–1 条，共 188 条 · 第 1 页')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: '综合费率' }));
    expect(await screen.findByText('墨西哥')).toBeInTheDocument();
    expect(screen.getByText('手机')).toBeInTheDocument();
    expect(screen.getByText('CNY 0.300000')).toBeInTheDocument();
    expect(screen.getByText('0.300000')).toBeInTheDocument();
    expect(screen.getAllByText('CNY 0.31')).toHaveLength(2);
    expect(screen.getAllByText('1.02')).toHaveLength(2);
    expect(screen.queryByText(/ASR|LLM|TTS|线路成本|毛利/)).not.toBeInTheDocument();
    expect(screen.queryByText('销售费率设置')).not.toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: '供应商成本费率' })).not.toBeInTheDocument();
    await waitFor(() => expect(getBillingCharges).toHaveBeenCalledWith('2026-01', undefined, undefined, 20, expect.any(AbortSignal)));
  });

  it('shows cost and margin only to the owner', async () => {
    vi.mocked(getBillingMargin).mockResolvedValue({
      period: '2026-01', reporting_currency: 'CNY', customer_amount: '0.30',
      line_cost: '0.05', ai_cost: '0.02', margin: '0.23', estimated: true,
      missing_components: Array.from({ length: 11 }, (_, index) => `charge:call_${index}`), cost_status: 'incomplete',
    });
    render(<MemoryRouter initialEntries={['/billing?period=2026-01']}><BillingPage role="owner" /></MemoryRouter>);

    expect(await screen.findByText('成本与毛利')).toBeInTheDocument();
    expect(screen.getByText('CNY 0.05')).toBeInTheDocument();
    expect(screen.getByText('CNY 0.02')).toBeInTheDocument();
    expect(screen.getByText('CNY 0.23')).toBeInTheDocument();
    expect(screen.getByText('发现 11 项数据缺项，暂不计入，补齐后自动纳入。')).toBeInTheDocument();
    expect(getBillingMargin).toHaveBeenCalledWith('2026-01', expect.any(AbortSignal));
  });

  it('paginates with total count and page size options', async () => {
    render(<MemoryRouter initialEntries={['/billing?period=2026-01']}><BillingPage /></MemoryRouter>);

    expect(await screen.findByText('第 1–1 条，共 188 条 · 第 1 页')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '下一页' }));
    await waitFor(() => expect(getBillingCharges).toHaveBeenCalledWith('2026-01', 'next-2', undefined, 20, expect.any(AbortSignal)));
    expect(screen.getByText('第 21–21 条，共 188 条 · 第 2 页')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '上一页' }));
    await waitFor(() => expect(getBillingCharges).toHaveBeenCalledWith('2026-01', undefined, 'prev-1', 20, expect.any(AbortSignal)));
    fireEvent.click(screen.getByRole('button', { name: '每页' }));
    fireEvent.click(screen.getByRole('option', { name: '每页 50 条' }));
    await waitFor(() => expect(getBillingCharges).toHaveBeenCalledWith('2026-01', undefined, undefined, 50, expect.any(AbortSignal)));
  });

  it('changes the billing period through the shared calendar', async () => {
    render(<MemoryRouter initialEntries={['/billing?period=2026-02']}><BillingPage /></MemoryRouter>);

    expect(await screen.findByText('第 1–1 条，共 188 条 · 第 1 页')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '时间范围' }));
    fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-01-01' } });
    fireEvent.change(screen.getByLabelText('结束日期'), { target: { value: '2026-01-20' } });
    fireEvent.click(screen.getByRole('button', { name: '应用' }));

    await waitFor(() => expect(getBillingCharges).toHaveBeenCalledWith('2026-01', undefined, undefined, 20, expect.any(AbortSignal)));
  });

  it('keeps the page usable with an invalid period URL', async () => {
    render(<MemoryRouter initialEntries={['/billing?period=2026-13']}><BillingPage /></MemoryRouter>);

    expect(await screen.findByRole('button', { name: '时间范围' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '费用账单' })).toBeInTheDocument();
  });

  it('keeps supplier cost APIs inaccessible to non-owner roles', async () => {
    render(<MemoryRouter initialEntries={['/billing?period=2026-01&tab=costs']}><BillingPage role="admin" /></MemoryRouter>);

    expect(await screen.findByRole('tabpanel', { name: '费用明细' })).toBeVisible();
    expect(screen.queryByRole('tab', { name: '供应商成本费率' })).not.toBeInTheDocument();
    expect(getSupplierCostRates).not.toHaveBeenCalled();
    expect(listTrunks).not.toHaveBeenCalled();
  });

  it('lets the owner add a supplier cost rate and recalculate an estimate', async () => {
    vi.mocked(listTrunks).mockResolvedValue({ items: [{ trunk_id: 'trunk-1', display_name: '12voip' }] } as any);
    vi.mocked(createSupplierCostRate).mockResolvedValue({ rate_version_id: 'cost-rate-1' } as any);
    vi.mocked(recalculateLineCost).mockResolvedValue({ call_id: 'call_12345678901234567890', revision: 2 } as any);
    render(<MemoryRouter initialEntries={['/billing?period=2026-01&tab=rates']}><BillingPage role="owner" /></MemoryRouter>);

    fireEvent.click(screen.getByRole('tab', { name: '供应商成本费率' }));
    expect(screen.getByRole('tab', { name: '供应商成本费率' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tabpanel', { name: '供应商成本费率' })).toBeVisible();
    expect(document.querySelector('.supplier-rate-panel')?.tagName).toBe('SECTION');
    expect(document.querySelector('.supplier-rate-panel')?.closest('details')).toBeNull();
    fireEvent.change(await screen.findByLabelText('最低计费秒数'), { target: { value: '60' } });
    fireEvent.change(screen.getByLabelText('计费步长'), { target: { value: '60' } });
    fireEvent.click(screen.getByRole('button', { name: '添加成本费率' }));
    await waitFor(() => expect(createSupplierCostRate).toHaveBeenCalledWith(expect.objectContaining({
      trunk_id: 'trunk-1', minimum_billable_seconds: 60, billing_increment_seconds: 60,
    })));

    fireEvent.click(screen.getByRole('tab', { name: '线路估算' }));
    fireEvent.click(await screen.findByRole('button', { name: '重算' }));
    fireEvent.change(screen.getByLabelText('重算原因'), { target: { value: '修正最低计费规则' } });
    fireEvent.click(screen.getByRole('button', { name: '确认重算' }));
    await waitFor(() => expect(recalculateLineCost).toHaveBeenCalledWith('call_12345678901234567890', 1, '修正最低计费规则'));
  });

  it('lets the owner add a country rate without changing the billing start', async () => {
    vi.mocked(getTenantBilling).mockResolvedValue({
      tenant_id: 'tenant_default', billing_started_at: '2026-01-01T00:00:00Z', currency: 'EUR',
      timezone: 'Asia/Shanghai',
    });
    vi.mocked(createBillingRate).mockResolvedValue({
      rate_id: 'rate-new', country_code: 'US', number_type: 'any', destination_prefix: '+1',
      currency: 'EUR', unit_price_per_minute: '0.020000', connection_fee: '0.039000',
      effective_from: '2026-01-01T00:00:00Z', effective_to: null,
    });
    render(<MemoryRouter initialEntries={['/billing?period=2026-01']}><BillingPage role="owner" /></MemoryRouter>);

    fireEvent.click(screen.getByRole('tab', { name: '销售费率' }));
    await waitFor(() => expect(document.querySelector('form.billing-rate-form:not(.supplier-rate-form)')).not.toBeNull());
    expect(document.querySelector('.billing-admin-panel')?.tagName).toBe('SECTION');
    expect(document.querySelector('.billing-admin-panel')?.closest('details')).toBeNull();
    expect(document.querySelector('.sales-rate-table')).toHaveClass('data-table');
    expect(screen.getByText('销售费率设置')).toBeVisible();
    expect(screen.getByText('计费中')).toBeVisible();
    expect(screen.getByLabelText('账单币种')).toBeDisabled();
    expect(screen.queryByRole('button', { name: '保存计费设置' })).not.toBeInTheDocument();
    expect(screen.queryByLabelText('启用当前 Tenant 计费')).not.toBeInTheDocument();
    const customerRateFields = within(document.querySelector('form.billing-rate-form:not(.supplier-rate-form)')!);
    fireEvent.click(customerRateFields.getByLabelText('号码类型'));
    fireEvent.click(screen.getByRole('option', { name: '全部' }));
    fireEvent.change(customerRateFields.getByLabelText('国家代码'), { target: { value: 'US' } });
    fireEvent.change(customerRateFields.getByLabelText('目的地前缀'), { target: { value: '+1' } });
    fireEvent.change(customerRateFields.getByLabelText('分钟售价'), { target: { value: '0.020000' } });
    fireEvent.change(customerRateFields.getByLabelText('每次接通费'), { target: { value: '0.039000' } });
    fireEvent.click(screen.getByRole('button', { name: '添加费率' }));

    await waitFor(() => expect(createBillingRate).toHaveBeenCalledWith(expect.objectContaining({
      country_code: 'US', number_type: 'any', destination_prefix: '+1', unit_price_per_minute: '0.020000',
      connection_fee: '0.039000', currency: 'EUR', timezone: 'Asia/Shanghai',
    })));
    expect(screen.getByText('国家费率已添加')).toBeInTheDocument();
  });

  it('starts billing when the owner adds the first country rate', async () => {
    vi.mocked(getBillingRates).mockResolvedValue({ items: [] });
    vi.mocked(getTenantBilling).mockResolvedValue({
      tenant_id: 'tenant_default', billing_started_at: null, currency: null, timezone: null,
    });
    vi.mocked(createBillingRate).mockImplementation(async () => {
      vi.mocked(getTenantBilling).mockResolvedValue({
        tenant_id: 'tenant_default', billing_started_at: '2026-01-01T00:00:00Z', currency: 'CNY',
        timezone: 'Asia/Shanghai',
      });
      return {
        rate_id: 'rate-new', country_code: 'MX', number_type: 'mobile', destination_prefix: '+52',
        currency: 'CNY', unit_price_per_minute: '0.300000', connection_fee: '0.000000',
        effective_from: '2026-01-01T00:00:00Z', effective_to: null,
      };
    });
    render(<MemoryRouter initialEntries={['/billing?period=2026-01']}><BillingPage role="owner" /></MemoryRouter>);

    fireEvent.click(screen.getByRole('tab', { name: '销售费率' }));
    expect(await screen.findByText('未开通')).toBeInTheDocument();
    expect(screen.getByLabelText('账单币种')).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: '添加费率' }));

    await waitFor(() => expect(createBillingRate).toHaveBeenCalledWith(expect.objectContaining({
      currency: 'CNY', timezone: 'Asia/Shanghai',
    })));
    expect(screen.getByText('国家费率已添加，当前 Tenant 计费已开通')).toBeInTheDocument();
    expect(await screen.findByText('计费中')).toBeInTheDocument();
    expect(screen.getByLabelText('账单币种')).toBeDisabled();
  });
});
