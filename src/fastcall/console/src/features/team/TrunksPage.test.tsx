import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import TrunksPage from './TrunksPage';
import * as api from './api';

vi.mock('./api', () => ({
  listTrunks: vi.fn(),
  listGrants: vi.fn(),
  createTrunk: vi.fn(),
  updateTrunk: vi.fn(),
}));

const trunkFixture = {
  trunk_id: 'trunk-a', code: 'a', display_name: 'A', destination_prefix: '1',
  admin_status: 'enabled', health_state: 'healthy', max_concurrent_calls: 10,
  calls_per_minute: 60, state_version: 1, host: 'sip.example.com', port: 5060,
  transport: 'udp', register: true, sip_username: 'user', from_user: '',
  caller_id_in_from: false, outbound_plus_replacement: '', password_configured: true,
  password_set_at: null, config_revision: 1, registration_state: 'reged',
  apply_state: 'applied', applied_config_revision: 1, apply_error: null,
};

describe('TrunksPage', () => {
  it('counts disabled grants as reserved physical capacity', async () => {
    vi.mocked(api.listTrunks).mockResolvedValue({ items: [trunkFixture] });
    vi.mocked(api.listGrants).mockResolvedValue({ items: [{
      grant_id: 'grant-a', tenant_id: 'tenant-a', trunk_id: 'trunk-a', status: 'disabled',
      max_concurrent_calls: 10, calls_per_minute: 60, state_version: 2,
    }] });

    render(<TrunksPage />);
    expect(await screen.findByText('已分配 10 / 10')).toBeInTheDocument();
    expect(screen.getByText('已分配 60 / 60')).toBeInTheDocument();
  });

  it('registers a provider with host and credentials in one form', async () => {
    vi.mocked(api.listTrunks).mockResolvedValue({ items: [] });
    vi.mocked(api.listGrants).mockResolvedValue({ items: [] });
    vi.mocked(api.createTrunk).mockResolvedValue(trunkFixture);
    const { container } = render(<TrunksPage />);

    fireEvent.change(await screen.findByLabelText('显示名称'), { target: { value: '12VoIP' } });
    fireEvent.change(screen.getByLabelText('SIP 主机'), { target: { value: 'sip.12voip.com' } });
    fireEvent.change(screen.getByLabelText('SIP 用户名'), { target: { value: 'account-a' } });
    fireEvent.change(screen.getByLabelText('SIP 密码'), { target: { value: 'secret-a' } });
    fireEvent.change(screen.getByLabelText('目的前缀'), { target: { value: '86' } });
    fireEvent.submit(container.querySelector('form')!);

    await waitFor(() => expect(api.createTrunk).toHaveBeenCalledWith(expect.objectContaining({
      host: 'sip.12voip.com', sip_username: 'account-a',
      password: 'secret-a', register: true, destination_prefix: '86',
    })));
    expect(screen.queryByLabelText('线路 Code')).not.toBeInTheDocument();
  });

  it('hides credential fields for IP-whitelist providers', async () => {
    vi.mocked(api.listTrunks).mockResolvedValue({ items: [] });
    vi.mocked(api.listGrants).mockResolvedValue({ items: [] });
    render(<TrunksPage />);

    fireEvent.click(await screen.findByLabelText('认证方式'));
    fireEvent.click(await screen.findByRole('option', { name: 'IP 白名单（无账号密码）' }));
    expect(screen.queryByLabelText('SIP 用户名')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('SIP 密码')).not.toBeInTheDocument();
  });
});
