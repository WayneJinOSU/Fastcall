import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import TrunksPage from './TrunksPage';
import * as api from './api';

vi.mock('./api', () => ({
  browseTrunks: vi.fn(),
  createTrunk: vi.fn(),
  updateTrunk: vi.fn(),
}));

const trunkFixture = {
  trunk_id: 'trunk-a', code: 'a', display_name: 'A', destination_prefix: '1',
  admin_status: 'enabled', health_state: 'healthy', max_concurrent_calls: 10,
  calls_per_minute: 60, state_version: 1, host: 'sip.example.com', port: 5060,
  transport: 'udp', outbound_proxy: null, auth_realm: null, from_domain: null,
  register: true, sip_username: 'user', from_user: '',
  caller_id_in_from: false, outbound_plus_replacement: '', password_configured: true,
  password_set_at: null, config_revision: 1, registration_state: 'reged',
  apply_state: 'applied', applied_config_revision: 1, apply_error: null,
};

describe('TrunksPage', () => {
  it('counts disabled grants as reserved physical capacity', async () => {
    vi.mocked(api.browseTrunks).mockResolvedValue({ items: [{
      ...trunkFixture, allocated_concurrent_calls: 10, allocated_calls_per_minute: 60,
    }], total: 1, next_cursor: null });

    render(<MemoryRouter><TrunksPage /></MemoryRouter>);
    expect(await screen.findByText('已分配 10 / 10')).toBeInTheDocument();
    expect(screen.getByText('已分配 60 / 60')).toBeInTheDocument();
  });

  it('registers a provider with host and credentials in one form', async () => {
    vi.mocked(api.browseTrunks).mockResolvedValue({ items: [], total: 0, next_cursor: null });
    vi.mocked(api.createTrunk).mockResolvedValue(trunkFixture);
    const { container } = render(<MemoryRouter><TrunksPage /></MemoryRouter>);

    fireEvent.change(await screen.findByLabelText('显示名称'), { target: { value: '12VoIP' } });
    fireEvent.change(screen.getByLabelText('SIP 主机'), { target: { value: 'sip.12voip.com' } });
    fireEvent.change(screen.getByLabelText('SIP 用户名'), { target: { value: 'account-a' } });
    fireEvent.change(screen.getByLabelText('SIP 密码'), { target: { value: 'secret-a' } });
    fireEvent.change(screen.getByLabelText('目的前缀'), { target: { value: '86' } });
    fireEvent.change(screen.getByLabelText('固定信令代理'), { target: { value: '77.72.169.129' } });
    fireEvent.change(screen.getByLabelText('鉴权域'), { target: { value: 'sip.12voip.com' } });
    fireEvent.change(screen.getByLabelText('From 域'), { target: { value: 'sip.12voip.com' } });
    fireEvent.submit(container.querySelector('form')!);

    await waitFor(() => expect(api.createTrunk).toHaveBeenCalledWith(expect.objectContaining({
      host: 'sip.12voip.com', sip_username: 'account-a',
      password: 'secret-a', register: true, destination_prefix: '86',
      outbound_proxy: '77.72.169.129', auth_realm: 'sip.12voip.com',
      from_domain: 'sip.12voip.com',
    })));
    expect(screen.queryByLabelText('线路 Code')).not.toBeInTheDocument();
  });

  it('loads a fixed proxy for editing and clears it with an empty value', async () => {
    vi.mocked(api.browseTrunks).mockResolvedValue({ items: [{
      ...trunkFixture, outbound_proxy: '77.72.169.129', auth_realm: 'sip.example.com',
      from_domain: 'sip.example.com',
    }], total: 1, next_cursor: null });
    vi.mocked(api.updateTrunk).mockResolvedValue(trunkFixture);
    render(<MemoryRouter><TrunksPage /></MemoryRouter>);

    fireEvent.click(await screen.findByRole('button', { name: '编辑' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByLabelText('固定信令代理')).toHaveValue('77.72.169.129');
    fireEvent.change(within(dialog).getByLabelText('固定信令代理'), { target: { value: '' } });
    fireEvent.submit(dialog);

    await waitFor(() => expect(api.updateTrunk).toHaveBeenCalledWith('trunk-a', expect.objectContaining({
      outbound_proxy: '', auth_realm: 'sip.example.com', from_domain: 'sip.example.com',
      expected_state_version: 1,
    })));
  });

  it('hides credential fields for IP-whitelist providers', async () => {
    vi.mocked(api.browseTrunks).mockResolvedValue({ items: [], total: 0, next_cursor: null });
    render(<MemoryRouter><TrunksPage /></MemoryRouter>);

    fireEvent.click(await screen.findByLabelText('认证方式'));
    fireEvent.click(await screen.findByRole('option', { name: 'IP 白名单（无账号密码）' }));
    expect(screen.queryByLabelText('SIP 用户名')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('SIP 密码')).not.toBeInTheDocument();
  });

  it('shows a filtered empty state instead of an unregistered state', async () => {
    vi.mocked(api.browseTrunks).mockResolvedValue({ items: [], total: 0, next_cursor: null });
    render(<MemoryRouter initialEntries={['/trunks?search=missing']}><TrunksPage /></MemoryRouter>);
    expect(await screen.findByText('没有匹配的 SIP 线路')).toBeInTheDocument();
    expect(screen.queryByText('还没有 SIP 线路')).not.toBeInTheDocument();
  });

  it('hides stale pagination while a health filter request is pending', async () => {
    let resolveSecond: (value: any) => void = () => {};
    vi.mocked(api.browseTrunks)
      .mockResolvedValueOnce({ items: [trunkFixture], total: 2, next_cursor: 'cursor-2' })
      .mockReturnValueOnce(new Promise(resolve => { resolveSecond = resolve; }));
    render(<MemoryRouter><TrunksPage /></MemoryRouter>);
    expect(await screen.findByRole('button', { name: '下一页' })).toBeEnabled();
    fireEvent.click(screen.getByLabelText('健康状态'));
    fireEvent.click(screen.getByRole('option', { name: '健康' }));
    expect(screen.queryByRole('button', { name: '下一页' })).not.toBeInTheDocument();
    await act(async () => resolveSecond({ items: [], total: 0, next_cursor: null }));
  });
});
