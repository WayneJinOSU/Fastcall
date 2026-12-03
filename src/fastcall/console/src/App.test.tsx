import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import type { Mock } from 'vitest';
import App from './App';
import { api } from './api/client';

vi.mock('./api/client', () => ({ api: vi.fn(), setCsrfToken: vi.fn() }));
vi.mock('./features/apps/AppListPage', () => ({ default: () => <div>应用列表</div> }));
vi.mock('./features/team/TeamPage', () => ({ default: ({ tenant }: { tenant: { name: string } }) => <div>{tenant.name}详情</div> }));
const taskListMounts = vi.hoisted(() => vi.fn());
vi.mock('./features/tasks/TaskListPage', async () => {
  const { useEffect } = await import('react');
  return { default: () => {
    useEffect(() => { taskListMounts(); }, []);
    return <div>任务列表</div>;
  } };
});

const apiMock = api as unknown as Mock;
const owner = {
  actor_id: 'admin', csrf_token: 'csrf-a', role: 'owner', tenant_id: 'tenant-a',
};
const tenants = [
  { tenant_id: 'tenant-a', code: 'a', name: 'Tenant A', status: 'active' },
  { tenant_id: 'tenant-b', code: 'b', name: 'Tenant B', status: 'active' },
];

describe('App', () => {
  beforeEach(() => {
    apiMock.mockReset();
    taskListMounts.mockReset();
    apiMock.mockImplementation((path: string, options?: RequestInit) => {
      if (path === '/session') return Promise.resolve(owner);
      if (path === '/tenants') return Promise.resolve({ items: tenants });
      if (path === '/tenant-switch') {
        const tenantId = JSON.parse(String(options?.body)).tenant_id as string;
        return Promise.resolve({ ...owner, csrf_token: `csrf-${tenantId}`, tenant_id: tenantId });
      }
      return Promise.reject(new Error(`Unexpected request: ${path}`));
    });
  });

  it('uses client-side navigation after switching tenants', async () => {
    render(<MemoryRouter initialEntries={['/apps']}><App /></MemoryRouter>);
    fireEvent.change(await screen.findByRole('combobox', { name: '当前团队' }), { target: { value: 'tenant-b' } });

    await waitFor(() => expect(apiMock).toHaveBeenCalledWith('/tenant-switch', expect.objectContaining({ method: 'POST' })));
    expect(await screen.findByText('任务列表')).toBeInTheDocument();
    expect(screen.queryByText('应用列表')).not.toBeInTheDocument();
  });

  it('reloads the current page data when the tenant changes', async () => {
    render(<MemoryRouter initialEntries={['/tasks']}><App /></MemoryRouter>);
    await screen.findByRole('combobox', { name: '当前团队' });
    await waitFor(() => expect(taskListMounts).toHaveBeenCalledTimes(1));

    fireEvent.change(screen.getByRole('combobox', { name: '当前团队' }), { target: { value: 'tenant-b' } });

    await waitFor(() => expect(taskListMounts).toHaveBeenCalledTimes(2));
  });

  it('does not switch back when leaving a Tenant detail page', async () => {
    render(<MemoryRouter initialEntries={['/tenants/tenant-a']}><App /></MemoryRouter>);
    fireEvent.change(await screen.findByRole('combobox', { name: '当前团队' }), { target: { value: 'tenant-b' } });

    expect(await screen.findByText('任务列表')).toBeInTheDocument();
    const switches = apiMock.mock.calls.filter(([path]) => path === '/tenant-switch');
    expect(switches).toHaveLength(1);
    expect(JSON.parse(String(switches[0][1]?.body)).tenant_id).toBe('tenant-b');
  });
});
