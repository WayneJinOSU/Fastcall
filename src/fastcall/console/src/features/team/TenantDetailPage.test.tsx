import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import TeamPage from './TeamPage';
import * as api from './api';

vi.mock('./api', () => ({
  listMembers: vi.fn(),
  listMemberCandidates: vi.fn(),
  listCredentials: vi.fn(),
  listTenantGrants: vi.fn(),
  listTrunks: vi.fn(),
  revealCredential: vi.fn(),
  createTenantAccount: vi.fn(),
}));

describe('TenantDetailPage', () => {
  it('explains owner membership and keeps grant scoped to the current tenant', async () => {
    vi.mocked(api.listMembers).mockResolvedValue({ items: [] });
    vi.mocked(api.listMemberCandidates).mockResolvedValue({ items: [] });
    vi.mocked(api.listCredentials).mockResolvedValue({ items: [] });
    vi.mocked(api.listTenantGrants).mockResolvedValue({ items: [] });
    vi.mocked(api.listTrunks).mockResolvedValue({ items: [] });
    const tenant = { tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', status: 'active' };

    render(<TeamPage role="owner" tenant={tenant} />);
    expect(await screen.findByText(/Organization owner 可以直接管理此 Tenant/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '新建账号并加入' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: '线路额度' }));
    expect(screen.getByText('Tenant 线路额度')).toBeInTheDocument();
    expect(screen.queryByLabelText('授权团队 ID')).not.toBeInTheDocument();
  });

  it('copies the primary token through the scoped reveal endpoint', async () => {
    const credential = {
      credential_id: 'cred-1', kind: 'tenant', name: 'Primary', lookup_prefix: 'prefix',
      masked_value: '••••••••abcd', copyable: true, status: 'active',
    };
    vi.mocked(api.listMembers).mockResolvedValue({ items: [] });
    vi.mocked(api.listMemberCandidates).mockResolvedValue({ items: [] });
    vi.mocked(api.listCredentials).mockResolvedValue({ items: [credential] });
    vi.mocked(api.listTenantGrants).mockResolvedValue({ items: [] });
    vi.mocked(api.listTrunks).mockResolvedValue({ items: [] });
    vi.mocked(api.revealCredential).mockResolvedValue({ token: 'full-token' });
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    const tenant = { tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', status: 'active' };

    render(<TeamPage role="owner" tenant={tenant} />);
    fireEvent.click(screen.getByRole('tab', { name: 'API 凭据' }));
    fireEvent.click(await screen.findByRole('button', { name: '复制 Token' }));

    await waitFor(() => expect(api.revealCredential).toHaveBeenCalledWith('cred-1'));
    expect(writeText).toHaveBeenCalledWith('full-token');
  });

  it('shows the initial password in a modal after creating an account', async () => {
    vi.mocked(api.listMembers).mockResolvedValue({ items: [] });
    vi.mocked(api.listMemberCandidates).mockResolvedValue({ items: [] });
    vi.mocked(api.listCredentials).mockResolvedValue({ items: [] });
    vi.mocked(api.listTenantGrants).mockResolvedValue({ items: [] });
    vi.mocked(api.listTrunks).mockResolvedValue({ items: [] });
    vi.mocked(api.createTenantAccount).mockResolvedValue({
      user: { user_id: 'user-9' },
      member: { user_id: 'user-9', email: 'wayne@example.com', display_name: 'Wayne', role: 'operator', status: 'active' },
      initial_password: 'one-time-secret',
    });
    const tenant = { tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', status: 'active' };
    const { container } = render(<TeamPage role="owner" tenant={tenant} />);

    fireEvent.change(await screen.findByLabelText('新账号邮箱'), { target: { value: 'wayne@example.com' } });
    fireEvent.change(screen.getByLabelText('新账号显示名'), { target: { value: 'Wayne' } });
    fireEvent.submit(container.querySelectorAll('form')[1]);

    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('one-time-secret')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: '复制' })).toBeInTheDocument();
    fireEvent.click(within(dialog).getByText('关闭', { selector: 'button' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});
