import { api } from '../../api/client';

export interface TenantItem {
  tenant_id: string;
  code: string;
  name: string;
  status: string;
}

export interface TenantMember {
  user_id: string;
  email: string;
  display_name: string;
  role: string;
  status: string;
}

export interface CredentialItem {
  credential_id: string;
  kind: string;
  name: string;
  lookup_prefix: string;
  masked_value: string;
  copyable: boolean;
  status: string;
}

export interface TrunkItem {
  trunk_id: string;
  code: string;
  display_name: string;
  destination_prefix: string;
  admin_status: string;
  health_state: string;
  max_concurrent_calls: number;
  calls_per_minute: number;
  state_version: number;
}

export interface GrantItem {
  grant_id: string;
  tenant_id: string;
  trunk_id: string;
  status: string;
  max_concurrent_calls: number;
  calls_per_minute: number;
  state_version: number;
}

export function listTenants() {
  return api<{ items: TenantItem[] }>('/tenants');
}

export function createTenant(name: string) {
  return api<TenantItem>('/tenants', { method: 'POST', body: JSON.stringify({ name }) });
}

export function setTenantStatus(tenant: TenantItem, status: string) {
  return api<TenantItem>(`/tenants/${tenant.tenant_id}/status`, {
    method: 'PUT', body: JSON.stringify({ status }),
  });
}

export function listMemberCandidates(query = '') {
  const suffix = query ? `?query=${encodeURIComponent(query)}` : '';
  return api<{ items: TenantMember[] }>(`/tenant-member-candidates${suffix}`);
}

export function createTenantAccount(tenantId: string, email: string, displayName: string, role: string) {
  return api<{ user: { user_id: string }; member: TenantMember; initial_password: string }>(`/tenants/${tenantId}/accounts`, {
    method: 'POST', body: JSON.stringify({ email, display_name: displayName, role }),
  });
}

export function transferMembership(userId: string, tenantId: string, role: string) {
  return api<{ member: TenantMember }>(`/users/${userId}/tenant-membership`, {
    method: 'PUT', body: JSON.stringify({ tenant_id: tenantId, role }),
  });
}

export function listMembers() {
  return api<{ items: TenantMember[] }>('/tenant-members');
}

export function addMember(email: string, role: string) {
  return api<{ member: TenantMember }>('/tenant-members', {
    method: 'POST', body: JSON.stringify({ email, role }),
  });
}

export function listCredentials() {
  return api<{ items: CredentialItem[] }>('/credentials');
}

export function createCredential(name: string) {
  return api<{ credential: CredentialItem; token: string }>('/credentials', {
    method: 'POST', body: JSON.stringify({ name }),
  });
}

export function rotateCredential(credentialId: string) {
  return api<{ credential: CredentialItem; token: string }>(`/credentials/${credentialId}/rotate`, {
    method: 'POST',
  });
}

export function revealCredential(credentialId: string) {
  return api<{ token: string }>(`/credentials/${credentialId}/token`, { method: 'POST' });
}

export function revokeCredential(credentialId: string) {
  return api<CredentialItem>(`/credentials/${credentialId}/revoke`, { method: 'POST' });
}

export function createGrant(trunkId: string, tenantId: string, maxConcurrent: number, cpm: number) {
  return api(`/trunks/${trunkId}/grants`, {
    method: 'POST',
    body: JSON.stringify({
      tenant_id: tenantId,
      max_concurrent_calls: maxConcurrent,
      calls_per_minute: cpm,
    }),
  });
}

export function listTenantGrants() {
  return api<{ items: GrantItem[] }>('/tenant-grants');
}

export function listGrants() {
  return api<{ items: GrantItem[] }>('/grants');
}

export function listTrunks() {
  return api<{ items: TrunkItem[] }>('/trunks');
}

export function createTrunk(value: Record<string, string | number>) {
  return api<TrunkItem>('/trunks', { method: 'POST', body: JSON.stringify(value) });
}

export function setTrunkStatus(trunk: TrunkItem, status: string) {
  return api<TrunkItem>(`/trunks/${trunk.trunk_id}`, {
    method: 'PUT',
    body: JSON.stringify({ admin_status: status, expected_state_version: trunk.state_version }),
  });
}
