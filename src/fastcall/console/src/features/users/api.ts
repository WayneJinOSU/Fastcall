import { api } from '../../api/client';

export interface ConsoleUser {
  user_id: string;
  email: string;
  display_name: string;
  role: string;
  status: string;
  created_at: string;
  updated_at: string;
}

export interface PasswordResult {
  user: ConsoleUser;
  initial_password?: string;
  new_password?: string;
}

export function listUsers() {
  return api<{ items: ConsoleUser[] }>('/users');
}

export function inviteUser(email: string, displayName: string, role: string) {
  return api<PasswordResult>('/users/invite', {
    method: 'POST',
    body: JSON.stringify({ email, display_name: displayName, role }),
  });
}

export function changeUserRole(userId: string, role: string) {
  return api<ConsoleUser>(`/users/${userId}/role`, {
    method: 'PUT',
    body: JSON.stringify({ role }),
  });
}

export function setUserStatus(userId: string, status: string) {
  return api<ConsoleUser>(`/users/${userId}/status`, {
    method: 'PUT',
    body: JSON.stringify({ status }),
  });
}

export function resetUserPassword(userId: string) {
  return api<PasswordResult>(`/users/${userId}/password-reset`, { method: 'POST' });
}
