import { api } from '../../api/client';
import { RobotApp } from '../../api/types';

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
