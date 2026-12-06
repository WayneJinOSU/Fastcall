import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import LoginPage from './LoginPage';
import { api } from '../api/client';

vi.mock('../api/client', () => ({
  api: vi.fn(),
  ApiError: class ApiError extends Error {},
}));

const session = { actor_id: 'admin', csrf_token: 'csrf', role: 'owner', tenant_id: 'tenant-a' };

describe('LoginPage', () => {
  beforeEach(() => vi.mocked(api).mockReset());

  it('reveals the password without changing the login request', async () => {
    vi.mocked(api).mockResolvedValue(session);
    const onLogin = vi.fn();
    render(<LoginPage onLogin={onLogin} />);
    fireEvent.change(screen.getByLabelText('账号'), { target: { value: 'admin' } });
    fireEvent.change(screen.getByLabelText('密码'), { target: { value: 'secret' } });
    fireEvent.click(screen.getByRole('button', { name: '显示密码' }));
    expect(screen.getByLabelText('密码')).toHaveAttribute('type', 'text');
    fireEvent.click(screen.getByRole('button', { name: '隐藏密码' }));
    expect(screen.getByLabelText('密码')).toHaveAttribute('type', 'password');
    fireEvent.click(screen.getByRole('button', { name: '进入工作台' }));
    await waitFor(() => expect(onLogin).toHaveBeenCalledWith(session));
    expect(api).toHaveBeenCalledWith('/login', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ actor_id: 'admin', password: 'secret' }),
    }));
  });
});
