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
    const { container } = render(<MemoryRouter initialEntries={['/tasks']}><AppShell actorId="admin" role="admin" tenants={tenants} activeTenantId="tenant-a" onLogout={vi.fn()}><div>内容</div></AppShell></MemoryRouter>);
    const nav = within(screen.getByLabelText('主导航'));
    expect(nav.getByRole('link', { name: 'Tenant 设置' })).toBeInTheDocument();
    expect(nav.queryByRole('link', { name: 'Tenant' })).not.toBeInTheDocument();
    expect(nav.queryByRole('link', { name: '全局账号' })).not.toBeInTheDocument();
    expect(nav.queryByRole('link', { name: 'SIP 线路' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '当前团队' })).not.toBeInTheDocument();
    expect(within(container.querySelector('header')!).getByText('Tenant A')).toBeInTheDocument();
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
    const actorId = 'tenant-operator-with-a-very-long-id-that-must-not-cover-logout';
    render(<MemoryRouter initialEntries={['/apps']}><AppShell actorId={actorId} onLogout={onLogout}><div>内容</div></AppShell></MemoryRouter>);
    expect(screen.getByText(actorId)).toHaveAttribute('title', actorId);
    expect(screen.getByRole('button', { name: '退出登录' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '退出登录' }));
    expect(onLogout).toHaveBeenCalledOnce();
  });

  it('opens command navigation with a keyboard shortcut and follows the selected result', () => {
    render(<MemoryRouter initialEntries={['/tasks']}><AppShell actorId="admin" onLogout={vi.fn()}><div>内容</div></AppShell></MemoryRouter>);
    fireEvent.keyDown(document, { key: 'k', metaKey: true });
    const input = screen.getByLabelText('搜索页面或操作');
    expect(input).toHaveFocus();
    fireEvent.change(input, { target: { value: 'Robot' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(screen.queryByRole('dialog', { name: '快速导航' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Robot 应用' })).toHaveAttribute('aria-current', 'page');
  });

  it('closes command navigation with Escape and restores trigger focus', () => {
    render(<MemoryRouter initialEntries={['/tasks']}><AppShell actorId="admin" onLogout={vi.fn()}><div>内容</div></AppShell></MemoryRouter>);
    const trigger = screen.getByRole('button', { name: '快速导航，Command K' });
    fireEvent.click(trigger);
    fireEvent.change(screen.getByLabelText('搜索页面或操作'), { target: { value: '不存在的页面' } });
    expect(screen.getByText('没有匹配的结果')).toBeInTheDocument();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
  });

  it('opens and dismisses the mobile navigation drawer', () => {
    const { container } = render(<MemoryRouter initialEntries={['/tasks']}><AppShell actorId="admin" onLogout={vi.fn()}><div>内容</div></AppShell></MemoryRouter>);
    const trigger = screen.getByRole('button', { name: '打开导航' });
    fireEvent.click(trigger);
    expect(container.querySelector('.sidebar')).toHaveClass('mobile-open');
    expect(screen.getByRole('button', { name: '收起导航' })).toHaveFocus();
    expect(container.querySelector('main')).toHaveAttribute('aria-hidden', 'true');
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(container.querySelector('.sidebar')).not.toHaveClass('mobile-open');
    expect(container.querySelector('main')).not.toHaveAttribute('aria-hidden');
    expect(trigger).toHaveFocus();
    fireEvent.click(trigger);
    fireEvent.click(screen.getByRole('button', { name: '关闭导航' }));
    expect(container.querySelector('.sidebar')).not.toHaveClass('mobile-open');
  });
});
