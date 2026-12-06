import { api } from '../../api/client';

export interface TenantMembershipView {
  tenant_id: string;
  code: string;
  name: string;
  role: string;
}

export interface ConsoleUser {
  user_id: string;
  email: string;
  display_name: string;
  role: string;
  status: string;
  organization_role?: string | null;
  membership?: TenantMembershipView | null;
  created_at: string;
  updated_at: string;
}

export interface PasswordResult {
  user: ConsoleUser;
  initial_password?: string;
  new_password?: string;
}

export interface ConsoleUserBrowseResponse {
  items: ConsoleUser[];
  total: number;
  next_cursor: string | null;
}

export function browseUsers(values: Record<string, string | number | undefined>, signal?: AbortSignal) {
  const params = new URLSearchParams();
  Object.entries(values).forEach(([key, value]) => {
    if (value !== undefined && value !== '') params.set(key, String(value));
  });
  return api<ConsoleUserBrowseResponse>(`/users?${params}`, { signal });
}

export function listUsers() {
  return api<{ items: ConsoleUser[] }>('/users');
}

export function createUser(email: string, displayName: string) {
  return api<PasswordResult>('/users', {
    method: 'POST',
    body: JSON.stringify({ email, display_name: displayName }),
  });
}

export function transferMembership(userId: string, tenantId: string, role: string) {
  return api(`/users/${userId}/tenant-membership`, {
    method: 'PUT', body: JSON.stringify({ tenant_id: tenantId, role }),
  });
}

export function setUserStatus(userId: string, status: string) {
  return api<ConsoleUser>(`/users/${userId}/status`, {
    method: 'PUT', body: JSON.stringify({ status }),
  });
}

export function resetUserPassword(userId: string) {
  return api<PasswordResult>(`/users/${userId}/password-reset`, { method: 'POST' });
}
