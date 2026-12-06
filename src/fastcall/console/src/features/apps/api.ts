import { api } from '../../api/client';
import { RobotApp } from '../../api/types';

export interface RobotAppSummary {
  total: number;
  enabled: number;
  disabled: number;
  unpublished: number;
}

export interface RobotAppBrowseResponse {
  items: RobotApp[];
  total: number;
  next_cursor: string | null;
  summary: RobotAppSummary;
}

export function browseApps(values: Record<string, string | number | undefined>, signal?: AbortSignal) {
  const params = new URLSearchParams();
  Object.entries(values).forEach(([key, value]) => {
    if (value !== undefined && value !== '') params.set(key, String(value));
  });
  return api<RobotAppBrowseResponse>(`/robot-apps?${params}`, { signal });
}

export async function listApps() {
  return api<{ items: RobotApp[] }>('/robot-apps');
}

export function createApp(name: string) {
  return api<RobotApp>('/robot-apps', {
    method: 'POST',
    body: JSON.stringify({ name }),
  });
}

export function setAppEnabled(appId: string, enabled: boolean) {
  return api<RobotApp>(`/robot-apps/${appId}/enabled`, {
    method: 'PUT',
    body: JSON.stringify({ enabled }),
  });
}

export function updateAppQuota(
  appId: string,
  maxConcurrentCalls: number | null,
  callsPerMinute: number | null,
  expectedQuotaVersion: number,
) {
  return api<RobotApp>(`/robot-apps/${appId}/quota`, {
    method: 'PUT',
    body: JSON.stringify({
      max_concurrent_calls: maxConcurrentCalls,
      calls_per_minute: callsPerMinute,
      expected_quota_version: expectedQuotaVersion,
    }),
  });
}

export function duplicateApp(appId: string, name?: string) {
  return api<RobotApp>(`/robot-apps/${appId}/duplicate`, {
    method: 'POST',
    body: JSON.stringify(name ? { name } : {}),
  });
}

export function getApp(appId: string) {
  return api<RobotApp & { draft: { variables?: { key: string; type?: string }[] } }>(`/robot-apps/${appId}`);
}

export function getAppVersion(appId: string, versionId: string) {
  return api<{ app_config: { variables?: { key: string; type?: string }[] } }>(`/robot-apps/${appId}/versions/${versionId}`);
}
