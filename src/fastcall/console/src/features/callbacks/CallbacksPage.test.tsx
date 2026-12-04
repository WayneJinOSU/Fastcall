import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import CallbacksPage from './CallbacksPage';
import * as api from './api';

vi.mock('./api', () => ({
  getCallbackOverview: vi.fn(),
  getCallbackIssues: vi.fn(),
  addCallbackEndpoint: vi.fn(),
  deleteCallbackEndpoint: vi.fn(),
  rotateCallbackSecret: vi.fn(),
  testCallbackEndpoint: vi.fn(),
}));

const overview = {
  endpoints: [{ endpoint_id: 'ep-1', url: 'https://crm.example/callback', created_at: '' }],
  secret: { configured: true, key_version: 'v1', secret_set_at: null },
  issues: { failed: 0, retrying: 0 },
};

describe('CallbacksPage', () => {
  beforeEach(() => {
    vi.mocked(api.getCallbackOverview).mockResolvedValue(overview);
    vi.mocked(api.getCallbackIssues).mockResolvedValue({ failed: 0, retrying: 0, items: [] });
  });

  it('adds an endpoint and rotates the secret with a one-time modal', async () => {
    vi.mocked(api.addCallbackEndpoint).mockResolvedValue(overview.endpoints[0]);
    vi.mocked(api.rotateCallbackSecret).mockResolvedValue({ secret: 'one-time-secret', key_version: 'v1' });
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    const { container } = render(<CallbacksPage role="owner" />);

    fireEvent.change(await screen.findByLabelText('回调地址'), { target: { value: 'https://bi.example/hook' } });
    fireEvent.submit(container.querySelector('form')!);
    await waitFor(() => expect(api.addCallbackEndpoint).toHaveBeenCalledWith('https://bi.example/hook'));

    fireEvent.click(screen.getByRole('button', { name: '轮换密钥' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog.textContent).toContain('one-time-secret');
  });

  it('shows the test result inline', async () => {
    vi.mocked(api.testCallbackEndpoint).mockResolvedValue({
      test_event_id: 'test-1', http_status: 200, elapsed_ms: 120, error: null,
    });
    render(<CallbacksPage role="owner" />);
    fireEvent.click(await screen.findByRole('button', { name: '测试' }));
    expect(await screen.findByText(/HTTP 200 · 120 ms/)).toBeInTheDocument();
  });

  it('is read-only for operators', async () => {
    render(<CallbacksPage role="operator" />);
    await screen.findByText('https://crm.example/callback');
    expect(screen.queryByRole('button', { name: '测试' })).not.toBeInTheDocument();
    expect(screen.queryByLabelText('回调地址')).not.toBeInTheDocument();
  });
});
