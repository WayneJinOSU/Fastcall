import { render, screen } from '@testing-library/react';
import TrunksPage from './TrunksPage';
import * as api from './api';

vi.mock('./api', () => ({
  listTrunks: vi.fn(),
  listGrants: vi.fn(),
}));

describe('TrunksPage', () => {
  it('counts disabled grants as reserved physical capacity', async () => {
    vi.mocked(api.listTrunks).mockResolvedValue({ items: [{
      trunk_id: 'trunk-a', code: 'a', display_name: 'A', destination_prefix: '1',
      admin_status: 'enabled', health_state: 'healthy', max_concurrent_calls: 10,
      calls_per_minute: 60, state_version: 1,
    }] });
    vi.mocked(api.listGrants).mockResolvedValue({ items: [{
      grant_id: 'grant-a', tenant_id: 'tenant-a', trunk_id: 'trunk-a', status: 'disabled',
      max_concurrent_calls: 10, calls_per_minute: 60, state_version: 2,
    }] });

    render(<TrunksPage />);
    expect(await screen.findByText('已分配 10 / 10')).toBeInTheDocument();
    expect(screen.getByText('已分配 60 / 60')).toBeInTheDocument();
  });
});
