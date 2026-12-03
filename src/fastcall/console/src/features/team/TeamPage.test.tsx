import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import TenantListPage from './TenantListPage';
import * as api from './api';

vi.mock('./api', () => ({
  listTenants: vi.fn(),
  setTenantStatus: vi.fn(),
  createTenant: vi.fn(),
}));

describe('TenantListPage', () => {
  it('keeps disabled tenants discoverable and allows an owner to restore them', async () => {
    const disabled = { tenant_id: 'tenant-b', code: 'b', name: 'Tenant B', status: 'disabled' };
    vi.mocked(api.listTenants).mockResolvedValue({ items: [disabled] });
    vi.mocked(api.setTenantStatus).mockResolvedValue({ ...disabled, status: 'active' });

    render(<TenantListPage onEnter={vi.fn()} />);
    const restore = await screen.findByRole('button', { name: '恢复' });
    fireEvent.click(restore);

    await waitFor(() => expect(api.setTenantStatus).toHaveBeenCalledWith(disabled, 'active'));
  });
});
