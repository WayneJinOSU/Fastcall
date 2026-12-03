import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import UsersPage from './UsersPage';
import * as api from './api';
import * as teamApi from '../team/api';

vi.mock('./api', () => ({
  listUsers: vi.fn(),
  createUser: vi.fn(),
  transferMembership: vi.fn(),
}));
vi.mock('../team/api', () => ({
  listTenants: vi.fn(),
}));

describe('UsersPage', () => {
  it('creates an unassigned account without a legacy global role', async () => {
    vi.mocked(api.listUsers).mockResolvedValue({ items: [] });
    vi.mocked(teamApi.listTenants).mockResolvedValue({ items: [] });
    vi.mocked(api.createUser).mockResolvedValue({
      user: { user_id: 'user-1', email: 'new@example.com', display_name: 'New', role: 'viewer', status: 'active', created_at: '', updated_at: '' },
      initial_password: 'secret',
    });

    render(<UsersPage />);
    fireEvent.click(await screen.findByRole('button', { name: '＋ 创建账号' }));
    expect(screen.getByRole('dialog', { name: '创建账号' })).toHaveAttribute('aria-modal', 'true');
    expect(screen.getByLabelText('邮箱')).toHaveFocus();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog', { name: '创建账号' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '＋ 创建账号' }));
    fireEvent.change(screen.getByLabelText('邮箱'), { target: { value: 'new@example.com' } });
    fireEvent.change(screen.getByLabelText('显示名'), { target: { value: 'New' } });
    fireEvent.click(screen.getAllByRole('button', { name: '创建账号' }).at(-1)!);

    await waitFor(() => expect(api.createUser).toHaveBeenCalledWith('new@example.com', 'New'));
  });

  it('confirms transfer and preserves the current tenant role by default', async () => {
    const user = {
      user_id: 'user-1', email: 'admin@example.com', display_name: 'Admin', role: 'viewer', status: 'active',
      membership: { tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', role: 'admin' },
      created_at: '', updated_at: '',
    };
    const target = { tenant_id: 'tenant-b', code: 'b', name: 'Tenant B', status: 'active' };
    vi.mocked(api.listUsers).mockResolvedValue({ items: [user] });
    vi.mocked(teamApi.listTenants).mockResolvedValue({ items: [target] });
    vi.mocked(api.transferMembership).mockResolvedValue({});
    vi.spyOn(window, 'confirm').mockReturnValue(true);

    render(<UsersPage />);
    fireEvent.click(await screen.findByLabelText('admin@example.com 目标 Tenant'));
    fireEvent.click(await screen.findByRole('option', { name: 'Tenant B' }));
    fireEvent.click(screen.getByRole('button', { name: '转移' }));

    expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining('需要重新登录'));
    await waitFor(() => expect(api.transferMembership).toHaveBeenCalledWith('user-1', 'tenant-b', 'admin'));
  });
});
