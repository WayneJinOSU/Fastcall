import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import TaskCreatePage from './TaskCreatePage';
import { getAppVersion, listApps } from '../apps/api';
import { createTaskWithImport, previewImport } from './api';

vi.mock('../apps/api', () => ({ listApps: vi.fn(), getAppVersion: vi.fn() }));
vi.mock('./api', async () => {
  const actual = await vi.importActual<typeof import('./api')>('./api');
  return { ...actual, previewImport: vi.fn(), createTaskWithImport: vi.fn() };
});

const app = {
  app_id: 'app1', app_code: 'collection-robot', name: '催收机器人', enabled: true,
  current_release: { robot_app_version_id: 'v1', updated_by: 'a', updated_at: '' },
  updated_at: '2026-11-10T10:00:00Z',
  quota: { max_concurrent_calls: 10, calls_per_minute: 60, quota_version: 1, active_call_count: 0 },
};

describe('TaskCreatePage', () => {
  beforeEach(() => {
    vi.mocked(listApps).mockResolvedValue({ items: [app] } as any);
    vi.mocked(getAppVersion).mockResolvedValue({ app_config: { variables: [{ key: 'user_name', type: 'string' }] } } as any);
  });

  it('previews the uploaded file and creates the task with import', async () => {
    vi.mocked(previewImport).mockResolvedValue({
      total_rows: 2, valid_count: 2, errors: [], duplicates: [],
      sample: [{ row: 2, phone_last4: '8000', customer_contact_id: 'GD001' }],
    });
    vi.mocked(createTaskWithImport).mockResolvedValue({ task_id: 'task_1' } as any);
    const { container } = render(<MemoryRouter><TaskCreatePage /></MemoryRouter>);

    fireEvent.click(await screen.findByLabelText('机器人'));
    fireEvent.click(await screen.findByRole('option', { name: '催收机器人' }));
    fireEvent.change(screen.getByLabelText('任务名称'), { target: { value: '测试任务' } });

    const file = new File(['phone,user_name\n+8613800138000,王先生\n'], 'contacts.csv', { type: 'text/csv' });
    fireEvent.change(screen.getByLabelText('工单文件'), { target: { files: [file] } });
    await waitFor(() => expect(previewImport).toHaveBeenCalledWith('collection-robot', '86', file));
    expect(await screen.findByText(/可导入 2 条/)).toBeInTheDocument();

    fireEvent.submit(container.querySelector('form')!);
    await waitFor(() => expect(createTaskWithImport).toHaveBeenCalledOnce());
    const fields = vi.mocked(createTaskWithImport).mock.calls[0][0];
    expect(fields.name).toBe('测试任务');
    expect(fields.robot_code).toBe('collection-robot');
    expect(fields.timezone).toBe('Asia/Shanghai');
    expect(fields).not.toHaveProperty('max_concurrent_calls');
    expect(fields).not.toHaveProperty('calls_per_minute');
    expect(screen.getByText(/所有运行中的任务共享/)).toBeInTheDocument();
  });

  it('requires an app quota before creating an app-only task', async () => {
    vi.mocked(listApps).mockResolvedValue({ items: [{
      ...app,
      quota: { ...app.quota, max_concurrent_calls: null, calls_per_minute: null },
    }] } as any);
    render(<MemoryRouter><TaskCreatePage /></MemoryRouter>);
    fireEvent.click(await screen.findByLabelText('机器人'));
    fireEvent.click(await screen.findByRole('option', { name: '催收机器人' }));
    expect(screen.getByText(/尚未设置共享额度/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '创建并导入' })).toBeDisabled();
  });

  it('blocks submit when the preview has no valid contacts', async () => {
    vi.mocked(previewImport).mockResolvedValue({
      total_rows: 1, valid_count: 0,
      errors: [{ row: 2, column: 'phone', code: 'PHONE_INVALID', message: '号码无效' }],
      duplicates: [], sample: [],
    });
    const { container } = render(<MemoryRouter><TaskCreatePage /></MemoryRouter>);
    fireEvent.click(await screen.findByLabelText('机器人'));
    fireEvent.click(await screen.findByRole('option', { name: '催收机器人' }));
    const file = new File(['bad'], 'contacts.csv');
    fireEvent.change(screen.getByLabelText('工单文件'), { target: { files: [file] } });
    expect(await screen.findByText(/号码无效/)).toBeInTheDocument();
    fireEvent.submit(container.querySelector('form')!);
    expect(screen.getByRole('alert')).toHaveTextContent('没有可导入的联系人');
    expect(createTaskWithImport).not.toHaveBeenCalled();
  });
});
