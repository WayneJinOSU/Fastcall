import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import UsersPage from './UsersPage';
import * as api from './api';
import * as teamApi from '../team/api';

vi.mock('./api', () => ({
  browseUsers: vi.fn(),
  createUser: vi.fn(),
  transferMembership: vi.fn(),
}));
vi.mock('../team/api', () => ({
  listTenants: vi.fn(),
}));

describe('UsersPage', () => {
  it('creates an unassigned account without a legacy global role', async () => {
    vi.mocked(api.browseUsers).mockResolvedValue({ items: [], total: 0, next_cursor: null });
    vi.mocked(teamApi.listTenants).mockResolvedValue({ items: [] });
    vi.mocked(api.createUser).mockResolvedValue({
      user: { user_id: 'user-1', email: 'new@example.com', display_name: 'New', role: 'viewer', status: 'active', created_at: '', updated_at: '' },
      initial_password: 'secret',
    });

    render(<MemoryRouter><UsersPage /></MemoryRouter>);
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

  it('transfers through a modal and preserves the current tenant role by default', async () => {
    const user = {
      user_id: 'user-1', email: 'admin@example.com', display_name: 'Admin', role: 'viewer', status: 'active',
      membership: { tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', role: 'admin' },
      created_at: '', updated_at: '',
    };
    const target = { tenant_id: 'tenant-b', code: 'b', name: 'Tenant B', status: 'active' };
    vi.mocked(api.browseUsers).mockResolvedValue({ items: [user], total: 1, next_cursor: null });
    vi.mocked(teamApi.listTenants).mockResolvedValue({ items: [target] });
    vi.mocked(api.transferMembership).mockResolvedValue({});

    render(<MemoryRouter><UsersPage /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: '转移' }));
    const dialog = screen.getByRole('dialog', { name: '转移 Tenant' });
    expect(within(dialog).getByLabelText('Tenant 角色')).toHaveTextContent('admin');
    fireEvent.click(within(dialog).getByLabelText('目标 Tenant'));
    fireEvent.click(within(dialog).getByRole('option', { name: 'Tenant B' }));
    fireEvent.click(within(dialog).getByRole('button', { name: '确认转移' }));

    await waitFor(() => expect(api.transferMembership).toHaveBeenCalledWith('user-1', 'tenant-b', 'admin'));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });
});
