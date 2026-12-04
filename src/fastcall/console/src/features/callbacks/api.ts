import { api } from '../../api/client';

export interface CallbackEndpoint {
  endpoint_id: string;
  url: string;
  created_at: string;
}

export interface CallbackOverview {
  endpoints: CallbackEndpoint[];
  secret: { configured: boolean; key_version: string | null; secret_set_at: string | null };
  issues: { failed: number; retrying: number };
}

export interface CallbackIssue {
  delivery_id: string;
  event_type: string;
  task_id: string;
  task_name: string;
  endpoint_url: string;
  status: string;
  attempt_count: number;
  last_http_status: number | null;
  last_error: string | null;
}

export interface TestResult {
  test_event_id: string;
  http_status: number | null;
  elapsed_ms: number;
  error: string | null;
}

export function getCallbackOverview() {
  return api<CallbackOverview>('/callback/overview');
}

export function addCallbackEndpoint(url: string) {
  return api<CallbackEndpoint>('/callback/endpoints', { method: 'POST', body: JSON.stringify({ url }) });
}

export function deleteCallbackEndpoint(endpointId: string) {
  return api(`/callback/endpoints/${endpointId}`, { method: 'DELETE' });
}

export function rotateCallbackSecret() {
  return api<{ secret: string; key_version: string }>('/callback/secret', { method: 'POST' });
}

export function testCallbackEndpoint(endpointId: string) {
  return api<TestResult>(`/callback/endpoints/${endpointId}/test`, { method: 'POST' });
}

export function getCallbackIssues() {
  return api<{ failed: number; retrying: number; items: CallbackIssue[] }>('/callback/issues');
}
