import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import TenantListPage from './TenantListPage';
import * as api from './api';

vi.mock('./api', () => ({
  listTenants: vi.fn(),
  createTenant: vi.fn(),
  setTenantStatus: vi.fn(),
}));

describe('TenantListPage', () => {
  it('creates a tenant with only a name and enters it', async () => {
    vi.mocked(api.listTenants).mockResolvedValue({ items: [] });
    vi.mocked(api.createTenant).mockResolvedValue({
      tenant_id: 'tenant-1', code: 'tenant-abc', name: '演示团队', status: 'active',
    });
    const onEnter = vi.fn();
    const { container } = render(<TenantListPage onEnter={onEnter} />);

    expect(screen.queryByLabelText('团队编码')).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('团队名称'), { target: { value: '演示团队' } });
    fireEvent.submit(container.querySelector('form')!);

    await waitFor(() => expect(api.createTenant).toHaveBeenCalledWith('演示团队'));
    await waitFor(() => expect(onEnter).toHaveBeenCalledWith('tenant-1'));
  });
});
