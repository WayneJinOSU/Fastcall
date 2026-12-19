import { api } from '../../api/client';

export type BillingRate = {
  rate_id: string;
  country_code: string;
  number_type: 'any' | 'landline' | 'mobile';
  destination_prefix: string;
  currency: string;
  unit_price_per_minute: string;
  connection_fee: string;
  effective_from: string;
  effective_to: string | null;
};

export type BillingCharge = {
  call_id: string;
  billing_period: string | null;
  status: string;
  reason_code: string | null;
  billable_seconds: number | null;
  billable_minutes: number | null;
  country_code: string | null;
  number_type: string | null;
  unit_price_per_minute: string | null;
  currency: string | null;
  amount_minor: number | null;
};

export type BillingSummary = {
  period: string;
  billable_seconds: number;
  billable_minutes: number;
  amount_minor: number;
  charge_count: number;
  pending_count: number;
  currency: string | null;
};

export type BillingMargin = {
  period: string;
  reporting_currency: string;
  customer_amount: string;
  line_cost: string;
  ai_cost: string;
  margin: string | null;
  estimated: boolean;
  missing_components: string[];
  cost_status: string;
};

export type TenantBillingConfig = {
  tenant_id: string;
  enabled: boolean;
  currency: string | null;
  timezone: string | null;
  billing_policy_version: number;
};

export type BillingRateInput = {
  country_code: string;
  number_type: 'any' | 'landline' | 'mobile';
  destination_prefix: string;
  currency: string;
  unit_price_per_minute: string;
  connection_fee: string;
  effective_from: string;
  effective_to: string | null;
};

export function getTenantBilling(signal?: AbortSignal) {
  return api<TenantBillingConfig>('/billing/tenant', { signal });
}

export function configureTenantBilling(input: { enabled: boolean; currency: string; timezone: string }) {
  return api<TenantBillingConfig>('/billing/tenant', { method: 'PUT', body: JSON.stringify(input) });
}

export function createBillingRate(input: BillingRateInput) {
  return api<BillingRate & { tenant_enabled: boolean }>('/billing/rates', { method: 'POST', body: JSON.stringify(input) });
}

export function closeBillingRate(rateId: string) {
  return api<BillingRate>(`/billing/rates/${rateId}/close`, { method: 'PUT' });
}

export function getBillingRates(signal?: AbortSignal) {
  return api<{ items: BillingRate[] }>('/billing/rates', { signal });
}

export function getBillingCharges(period: string, cursor: string | undefined, beforeCursor: string | undefined, limit = 20, signal?: AbortSignal) {
  const params = new URLSearchParams({ period, limit: String(limit) });
  if (cursor) params.set('cursor', cursor);
  if (beforeCursor) params.set('before_cursor', beforeCursor);
  return api<{ items: BillingCharge[]; total: number; next_cursor: string | null; previous_cursor: string | null }>(`/billing/charges?${params}`, { signal });
}

export function getBillingSummary(period: string, signal?: AbortSignal) {
  return api<BillingSummary>(`/billing/summary?${new URLSearchParams({ period })}`, { signal });
}

export function getBillingMargin(period: string, signal?: AbortSignal) {
  return api<BillingMargin>(`/billing/margin?${new URLSearchParams({ period })}`, { signal });
}


export type SupplierCostRate = {
  rate_version_id: string;
  trunk_id: string;
  country_code: string;
  number_type: 'any' | 'landline' | 'mobile';
  destination_prefix: string;
  currency: string;
  unit_cost_per_minute: string;
  connection_fee: string;
  minimum_billable_seconds: number;
  billing_increment_seconds: number;
  effective_from: string;
  effective_to: string | null;
  revision: number;
};

export type SupplierCostRateInput = Omit<SupplierCostRate, 'rate_version_id' | 'revision'>;

export type LineCostEstimate = {
  call_id: string;
  billing_period: string | null;
  trunk_id: string | null;
  status: string;
  reason_code: string | null;
  next_attempt_at: string | null;
  actual_seconds: number | null;
  charged_seconds: number | null;
  unit_cost_per_minute: string | null;
  connection_fee: string | null;
  currency: string | null;
  amount: string | null;
  revision: number;
};

export function getSupplierCostRates(signal?: AbortSignal) {
  return api<{ items: SupplierCostRate[] }>('/billing/supplier-rates', { signal });
}

export function createSupplierCostRate(input: SupplierCostRateInput) {
  return api<SupplierCostRate>('/billing/supplier-rates', { method: 'POST', body: JSON.stringify(input) });
}

export function closeSupplierCostRate(rateId: string) {
  return api<SupplierCostRate>(`/billing/supplier-rates/${rateId}/close`, { method: 'PUT' });
}

export function getLineCostEstimates(period: string, cursor?: string, limit = 20, signal?: AbortSignal) {
  const params = new URLSearchParams({ period, limit: String(limit) });
  if (cursor) params.set('cursor', cursor);
  return api<{ items: LineCostEstimate[]; total: number; next_cursor: string | null }>(`/billing/line-estimates?${params}`, { signal });
}

export function recalculateLineCost(callId: string, expectedRevision: number, reason: string) {
  return api<LineCostEstimate>(`/billing/line-estimates/${callId}/recalculate`, {
    method: 'POST', body: JSON.stringify({ expected_revision: expectedRevision, reason }),
  });
}
