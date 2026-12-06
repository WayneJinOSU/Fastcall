import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import TenantListPage from './TenantListPage';
import * as api from './api';

vi.mock('./api', () => ({
  browseTenants: vi.fn(),
  createTenant: vi.fn(),
  setTenantStatus: vi.fn(),
}));

describe('TenantListPage', () => {
  it('creates a tenant with only a name and enters it', async () => {
    vi.mocked(api.browseTenants).mockResolvedValue({ items: [], total: 0, next_cursor: null });
    vi.mocked(api.createTenant).mockResolvedValue({
      tenant_id: 'tenant-1', code: 'tenant-abc', name: '演示团队', status: 'active',
    });
    const onEnter = vi.fn();
    const { container } = render(<MemoryRouter><TenantListPage onEnter={onEnter} /></MemoryRouter>);

    expect(screen.queryByLabelText('团队编码')).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('团队名称'), { target: { value: '演示团队' } });
    fireEvent.submit(container.querySelector('form')!);

    await waitFor(() => expect(api.createTenant).toHaveBeenCalledWith('演示团队'));
    await waitFor(() => expect(onEnter).toHaveBeenCalledWith('tenant-1'));
  });

  it('hides stale pagination while a new filter request is pending', async () => {
    const tenant = { tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', status: 'active' };
    let resolveSecond: (value: any) => void = () => {};
    vi.mocked(api.browseTenants)
      .mockResolvedValueOnce({ items: [tenant], total: 2, next_cursor: 'cursor-2' })
      .mockReturnValueOnce(new Promise(resolve => { resolveSecond = resolve; }));
    render(<MemoryRouter><TenantListPage onEnter={vi.fn()} /></MemoryRouter>);
    expect(await screen.findByRole('button', { name: '下一页' })).toBeEnabled();
    fireEvent.click(screen.getByLabelText('Tenant 状态'));
    fireEvent.click(screen.getByRole('option', { name: '正常' }));
    expect(screen.queryByRole('button', { name: '下一页' })).not.toBeInTheDocument();
    await act(async () => resolveSecond({ items: [], total: 0, next_cursor: null }));
  });

  it('shows tenant status failures without losing the current page', async () => {
    const tenant = { tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', status: 'active' };
    vi.mocked(api.browseTenants).mockResolvedValue({ items: [tenant], total: 1, next_cursor: null });
    vi.mocked(api.setTenantStatus).mockRejectedValue(new Error('不能停用最后一个 Tenant'));
    render(<MemoryRouter><TenantListPage onEnter={vi.fn()} /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: '停用' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('不能停用最后一个 Tenant');
    expect(screen.getByText('Tenant A')).toBeInTheDocument();
  });
});
