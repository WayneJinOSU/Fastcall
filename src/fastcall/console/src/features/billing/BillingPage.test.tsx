import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import BillingPage from './BillingPage';
import { getBillingCharges, getBillingMargin, getBillingRates, getBillingSummary } from './api';

vi.mock('./api', () => ({
  getBillingRates: vi.fn(),
  getBillingCharges: vi.fn(),
  getBillingSummary: vi.fn(),
  getBillingMargin: vi.fn(),
}));

describe('BillingPage', () => {
  beforeEach(() => {
    vi.mocked(getBillingRates).mockResolvedValue({ items: [{
      rate_id: 'rate-1', country_code: 'MX', number_type: 'mobile',
      destination_prefix: '+52', currency: 'CNY', unit_price_per_minute: '0.300000',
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
    }], next_cursor: null });
    vi.mocked(getBillingMargin).mockResolvedValue({
      period: '2026-01', reporting_currency: 'CNY', customer_amount: '0.30',
      line_cost: '0.05', ai_cost: '0.02', margin: '0.23', estimated: true,
      missing_components: [], cost_status: 'estimated',
    });
  });

  it('shows country rates and customer charges without provider cost details', async () => {
    render(<MemoryRouter initialEntries={['/billing?period=2026-01']}><BillingPage /></MemoryRouter>);

    expect(await screen.findByText('MX')).toBeInTheDocument();
    expect(screen.getByText('手机')).toBeInTheDocument();
    expect(screen.getByText('CNY 0.300000')).toBeInTheDocument();
    expect(screen.getByText('0.300000')).toBeInTheDocument();
    expect(screen.getAllByText('CNY 0.31')).toHaveLength(2);
    expect(screen.getAllByText('1.02')).toHaveLength(2);
    expect(screen.queryByText(/ASR|LLM|TTS|线路成本|毛利/)).not.toBeInTheDocument();
    await waitFor(() => expect(getBillingCharges).toHaveBeenCalledWith('2026-01', undefined, expect.any(AbortSignal)));
  });

  it('shows cost and margin only to the owner', async () => {
    render(<MemoryRouter initialEntries={['/billing?period=2026-01']}><BillingPage role="owner" /></MemoryRouter>);

    expect(await screen.findByText('成本与毛利')).toBeInTheDocument();
    expect(screen.getByText('CNY 0.05')).toBeInTheDocument();
    expect(screen.getByText('CNY 0.02')).toBeInTheDocument();
    expect(screen.getByText('CNY 0.23')).toBeInTheDocument();
    expect(getBillingMargin).toHaveBeenCalledWith('2026-01', expect.any(AbortSignal));
  });
});
