import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import AppShell from './AppShell';

describe('AppShell', () => {
  it('derives active navigation and breadcrumbs from the route', () => {
    render(<MemoryRouter initialEntries={['/reports/agent']}><AppShell actorId="admin" onLogout={vi.fn()}><div>内容</div></AppShell></MemoryRouter>);
    expect(screen.getByRole('link', { name: '通话技术分析' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: '外呼任务' })).not.toHaveAttribute('aria-current', 'page');
    expect(screen.getAllByText('技术观测')).toHaveLength(2);
    expect(screen.getByText('admin')).toBeInTheDocument();
  });

  it('keeps Robot navigation active on the editor route', () => {
    render(<MemoryRouter initialEntries={['/apps/app_1/edit']}><AppShell actorId="editor" onLogout={vi.fn()}><div>内容</div></AppShell></MemoryRouter>);
    const nav = within(screen.getByLabelText('主导航'));
    expect(nav.getByRole('link', { name: 'Robot 应用' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByText('编辑配置')).toBeInTheDocument();
  });

  it('links the parent breadcrumb back to the app list', () => {
    render(<MemoryRouter initialEntries={['/apps/app_1/edit']}><AppShell actorId="editor" onLogout={vi.fn()}><div>内容</div></AppShell></MemoryRouter>);
    const topbarLink = screen.getAllByRole('link', { name: 'Robot 应用' })
      .find(link => link.classList.contains('breadcrumb-link'));
    expect(topbarLink).toHaveAttribute('href', '/apps');
  });

  it('shows organization navigation only to owner and handles tenant switching', async () => {
    const onSwitch = vi.fn();
    const tenants = [
      { tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', status: 'active' },
      { tenant_id: 'tenant-b', code: 'b', name: 'Tenant B', status: 'active' },
    ];
    render(<MemoryRouter initialEntries={['/tasks']}><AppShell actorId="owner" role="owner" tenants={tenants} activeTenantId="tenant-a" onSwitch={onSwitch} onLogout={vi.fn()}><div>内容</div></AppShell></MemoryRouter>);
    const nav = within(screen.getByLabelText('主导航'));
    expect(nav.getByRole('link', { name: 'Tenant' })).toBeInTheDocument();
    expect(nav.getByRole('link', { name: '全局账号' })).toBeInTheDocument();
    expect(nav.getByRole('link', { name: 'SIP 线路' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '当前团队' }));
    fireEvent.click(await screen.findByRole('option', { name: 'Tenant B' }));
    expect(onSwitch).toHaveBeenCalledWith('tenant-b');
  });

  it('does not highlight the tenant list on a tenant detail route', () => {
    const tenants = [{ tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', status: 'active' }];
    render(<MemoryRouter initialEntries={['/tenants/tenant-a']}><AppShell actorId="owner" role="owner" tenants={tenants} activeTenantId="tenant-a" onLogout={vi.fn()}><div>成员</div></AppShell></MemoryRouter>);
    const nav = within(screen.getByLabelText('主导航'));
    expect(nav.getByRole('link', { name: 'Tenant 设置' })).toHaveAttribute('aria-current', 'page');
    expect(nav.getByRole('link', { name: 'Tenant' })).not.toHaveAttribute('aria-current', 'page');
  });

  it('shows only current tenant management to tenant admins', () => {
    const tenants = [{ tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', status: 'active' }];
    render(<MemoryRouter initialEntries={['/tasks']}><AppShell actorId="admin" role="admin" tenants={tenants} activeTenantId="tenant-a" onLogout={vi.fn()}><div>内容</div></AppShell></MemoryRouter>);
    const nav = within(screen.getByLabelText('主导航'));
    expect(nav.getByRole('link', { name: 'Tenant 设置' })).toBeInTheDocument();
    expect(nav.queryByRole('link', { name: 'Tenant' })).not.toBeInTheDocument();
    expect(nav.queryByRole('link', { name: '全局账号' })).not.toBeInTheDocument();
    expect(nav.queryByRole('link', { name: 'SIP 线路' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '当前团队' })).not.toBeInTheDocument();
    expect(screen.getByText('Tenant A')).toBeInTheDocument();
  });

  it('uses tenant management breadcrumbs instead of outbound task breadcrumbs', () => {
    const { container } = render(<MemoryRouter initialEntries={['/tenants/tenant-a']}><AppShell actorId="admin" onLogout={vi.fn()}><div>成员</div></AppShell></MemoryRouter>);
    const header = within(container.querySelector('header')!);
    expect(header.getByText('Tenant 管理')).toBeInTheDocument();
    expect(header.getByText('Tenant 设置')).toBeInTheDocument();
    expect(header.queryByText('外呼任务')).not.toBeInTheDocument();
  });

  it('calls onLogout from the sidebar logout button', () => {
    const onLogout = vi.fn();
    render(<MemoryRouter initialEntries={['/apps']}><AppShell actorId="admin" onLogout={onLogout}><div>内容</div></AppShell></MemoryRouter>);
    fireEvent.click(screen.getByRole('button', { name: '退出登录' }));
    expect(onLogout).toHaveBeenCalledOnce();
  });
});
