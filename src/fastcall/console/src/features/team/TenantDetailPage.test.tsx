import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ApiError } from '../../api/client';
import TeamPage from './TeamPage';
import * as api from './api';

vi.mock('./api', () => ({
  listMembers: vi.fn(),
  listMemberCandidates: vi.fn(),
  listCredentials: vi.fn(),
  listTenantGrants: vi.fn(),
  listTrunks: vi.fn(),
  updateGrant: vi.fn(),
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

  it('reallocates an existing grant with its optimistic state version', async () => {
    const grant = {
      grant_id: 'grant-a', tenant_id: 'tenant-a', trunk_id: 'trunk-a', status: 'enabled',
      max_concurrent_calls: 2, calls_per_minute: 30, state_version: 3,
    };
    const trunk = {
      trunk_id: 'trunk-a', code: 'trunk-public', display_name: 'Public Trunk', destination_prefix: '1',
    } as api.TrunkItem;
    vi.mocked(api.listMembers).mockResolvedValue({ items: [] });
    vi.mocked(api.listMemberCandidates).mockResolvedValue({ items: [] });
    vi.mocked(api.listCredentials).mockResolvedValue({ items: [] });
    vi.mocked(api.listTenantGrants)
      .mockResolvedValueOnce({ items: [grant] })
      .mockResolvedValue({ items: [{ ...grant, status: 'draining', max_concurrent_calls: 3, state_version: 4 }] });
    vi.mocked(api.listTrunks).mockResolvedValue({ items: [trunk] });
    vi.mocked(api.updateGrant)
      .mockRejectedValueOnce(new ApiError(409, 'STATE_VERSION_CONFLICT', 'Grant changed'))
      .mockResolvedValue({
        ...grant, max_concurrent_calls: 4, calls_per_minute: 60, status: 'draining', state_version: 5,
      });
    const tenant = { tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', status: 'active' };

    render(<TeamPage role="owner" tenant={tenant} />);
    fireEvent.click(screen.getByRole('tab', { name: '线路额度' }));
    fireEvent.click(await screen.findByRole('button', { name: '编辑额度' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByLabelText('编辑并发额度')).toHaveValue(2);
    expect(within(dialog).getByLabelText('编辑 CPM 额度')).toHaveValue(30);
    fireEvent.change(within(dialog).getByLabelText('编辑并发额度'), { target: { value: '4' } });
    fireEvent.change(within(dialog).getByLabelText('编辑 CPM 额度'), { target: { value: '60' } });
    fireEvent.submit(dialog);
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('已加载最新版本');
    expect(within(dialog).getByLabelText('编辑并发额度')).toHaveValue(4);
    fireEvent.submit(dialog);

    await waitFor(() => expect(api.updateGrant).toHaveBeenLastCalledWith('grant-a', {
      max_concurrent_calls: 4,
      calls_per_minute: 60,
      expected_state_version: 4,
    }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('does not expose grant editing to a non-owner', async () => {
    const grant = {
      grant_id: 'grant-a', tenant_id: 'tenant-a', trunk_id: 'trunk-a', status: 'enabled',
      max_concurrent_calls: 2, calls_per_minute: 30, state_version: 3,
    };
    vi.mocked(api.listMembers).mockResolvedValue({ items: [] });
    vi.mocked(api.listMemberCandidates).mockResolvedValue({ items: [] });
    vi.mocked(api.listCredentials).mockResolvedValue({ items: [] });
    vi.mocked(api.listTenantGrants).mockResolvedValue({ items: [grant] });

    render(<TeamPage role="admin" tenant={{ tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', status: 'active' }} />);
    fireEvent.click(screen.getByRole('tab', { name: '线路额度' }));

    expect(await screen.findByText('trunk-a')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '编辑额度' })).not.toBeInTheDocument();
  });

  it('locks close controls while saving and ignores stale completion after tenant change', async () => {
    const grant = {
      grant_id: 'grant-a', tenant_id: 'tenant-a', trunk_id: 'trunk-a', status: 'enabled',
      max_concurrent_calls: 2, calls_per_minute: 30, state_version: 3,
    };
    let resolveUpdate: (value: api.GrantItem) => void = () => {};
    vi.mocked(api.listMembers).mockResolvedValue({ items: [] });
    vi.mocked(api.listMemberCandidates).mockResolvedValue({ items: [] });
    vi.mocked(api.listCredentials).mockResolvedValue({ items: [] });
    vi.mocked(api.listTenantGrants).mockResolvedValue({ items: [grant] });
    vi.mocked(api.listTrunks).mockResolvedValue({ items: [] });
    vi.mocked(api.updateGrant).mockReturnValue(new Promise(resolve => { resolveUpdate = resolve; }));

    const tenant = { tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', status: 'active' };
    const { rerender } = render(<TeamPage role="owner" tenant={tenant} />);
    fireEvent.click(screen.getByRole('tab', { name: '线路额度' }));
    fireEvent.click(await screen.findByRole('button', { name: '编辑额度' }));
    fireEvent.change(screen.getByLabelText('编辑并发额度'), { target: { value: '4' } });
    const dialog = screen.getByRole('dialog');
    fireEvent.submit(dialog);
    expect(within(dialog).getByRole('button', { name: '取消' })).toBeDisabled();
    expect(within(dialog).getByRole('button', { name: '关闭' })).toBeDisabled();
    expect(within(dialog).getByLabelText('编辑并发额度')).toBeDisabled();
    expect(within(dialog).getByLabelText('编辑 CPM 额度')).toBeDisabled();
    expect(within(dialog).getByLabelText('额度状态')).toBeDisabled();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.getByRole('dialog')).toBeInTheDocument();

    rerender(<TeamPage role="owner" tenant={{ ...tenant, tenant_id: 'tenant-b', name: 'Tenant B' }} />);
    await act(async () => resolveUpdate({ ...grant, state_version: 4 }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('closes the grant editor when the tenant changes', async () => {
    const grant = {
      grant_id: 'grant-a', tenant_id: 'tenant-a', trunk_id: 'trunk-a', status: 'enabled',
      max_concurrent_calls: 2, calls_per_minute: 30, state_version: 3,
    };
    vi.mocked(api.listMembers).mockResolvedValue({ items: [] });
    vi.mocked(api.listMemberCandidates).mockResolvedValue({ items: [] });
    vi.mocked(api.listCredentials).mockResolvedValue({ items: [] });
    vi.mocked(api.listTenantGrants).mockResolvedValue({ items: [grant] });
    vi.mocked(api.listTrunks).mockResolvedValue({ items: [] });
    const tenant = { tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', status: 'active' };
    const { rerender } = render(<TeamPage role="owner" tenant={tenant} />);
    fireEvent.click(screen.getByRole('tab', { name: '线路额度' }));
    fireEvent.click(await screen.findByRole('button', { name: '编辑额度' }));

    rerender(<TeamPage role="owner" tenant={{ ...tenant, tenant_id: 'tenant-b', name: 'Tenant B' }} />);
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('ignores a stale conflict-refresh failure after tenant change', async () => {
    const grant = {
      grant_id: 'grant-a', tenant_id: 'tenant-a', trunk_id: 'trunk-a', status: 'enabled',
      max_concurrent_calls: 2, calls_per_minute: 30, state_version: 3,
    };
    let rejectRefresh: (reason: Error) => void = () => {};
    vi.mocked(api.listMembers).mockResolvedValue({ items: [] });
    vi.mocked(api.listMemberCandidates).mockResolvedValue({ items: [] });
    vi.mocked(api.listCredentials).mockResolvedValue({ items: [] });
    vi.mocked(api.listTenantGrants)
      .mockResolvedValueOnce({ items: [grant] })
      .mockReturnValueOnce(new Promise((_, reject) => { rejectRefresh = reject; }))
      .mockResolvedValue({ items: [] });
    vi.mocked(api.listTrunks).mockResolvedValue({ items: [] });
    vi.mocked(api.updateGrant).mockRejectedValue(new ApiError(409, 'STATE_VERSION_CONFLICT', 'changed'));
    const tenant = { tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', status: 'active' };
    const { rerender } = render(<TeamPage role="owner" tenant={tenant} />);
    fireEvent.click(screen.getByRole('tab', { name: '线路额度' }));
    fireEvent.click(await screen.findByRole('button', { name: '编辑额度' }));
    fireEvent.change(screen.getByLabelText('编辑并发额度'), { target: { value: '4' } });
    fireEvent.submit(screen.getByRole('dialog'));
    await waitFor(() => expect(api.listTenantGrants).toHaveBeenCalledTimes(2));

    rerender(<TeamPage role="owner" tenant={{ ...tenant, tenant_id: 'tenant-b', name: 'Tenant B' }} />);
    await act(async () => rejectRefresh(new Error('refresh failed')));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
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
