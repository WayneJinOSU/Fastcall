import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, useNavigate } from 'react-router-dom';
import CallListPage from './CallListPage';
import { getCall, getTranscriptHistory, listCalls } from './api';
import { listTasks } from '../tasks/api';
import { getAgentRecord, listAgentRecords } from '../../api/agentRecords';

vi.mock('./api', () => ({ listCalls: vi.fn(), getCall: vi.fn(), getTranscriptHistory: vi.fn() }));
vi.mock('../tasks/api', () => ({ listTasks: vi.fn() }));
vi.mock('../../api/agentRecords', () => ({ listAgentRecords: vi.fn(), getAgentRecord: vi.fn() }));

const call = {
  call_id: 'call_1', task_id: 'task_1', contact_id: 'contact_1', call_no: 1,
  status: 'succeeded', result_code: 'USER_HANGUP', retryable: false,
  robot_version_id: 'version_1', config_hash: 'hash', origination_uuid: 'origin',
  freeswitch_uuid: 'fs', claim_generation: 1, session_state: 'completed',
  session_ready_at: null, dial_phase: 'acknowledged', answered_by_human: true,
  raw_hangup_cause: null, hangup_source: 'user', failure_code: null,
  termination_reason: null, state_version: 1, created_at: '2026-12-05T06:31:00Z',
  dial_requested_at: null, dial_acknowledged_at: null, dialing_at: null,
  ringing_at: null, answered_at: null, conversation_started_at: null,
  ended_at: null, duration_sec: 52, task_name: '账务提醒', customer_task_id: 'customer-1',
};

function HistoryControls() {
  const navigate = useNavigate();
  return <button onClick={() => navigate(-1)}>测试后退</button>;
}

describe('CallListPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(listCalls).mockResolvedValue({ items: [call] as any, next_cursor: null });
    vi.mocked(getCall).mockResolvedValue(call as any);
    vi.mocked(listAgentRecords).mockResolvedValue({ items: [], summary: {}, next_cursor: null } as any);
    vi.mocked(getAgentRecord).mockResolvedValue({} as any);
    vi.mocked(getTranscriptHistory).mockResolvedValue({
      call_uuid: 'call_1', transcript_count: 1, message_count: 1, truncated: false,
      messages: [{ role: 'user', content: '你好', timestamp: 1764920000000 }],
    });
    vi.mocked(listTasks).mockResolvedValue({ items: [] } as any);
  });

  it('opens a quick-view drawer and restores the list after closing', async () => {
    render(<MemoryRouter initialEntries={['/calls']}><CallListPage /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('link', { name: 'call_1' }));
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    await waitFor(() => expect(getTranscriptHistory).toHaveBeenCalledWith('call_1', expect.any(AbortSignal)));
    expect(screen.getByText('查看完整详情')).toHaveAttribute('href', expect.stringContaining('from=calls'));
    fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.getByRole('link', { name: 'call_1' })).toBeInTheDocument();
  });

  it('keeps the full long call id available as a tooltip', async () => {
    const longCallId = 'call_ae3e4b52129449b182ca08e81398a71';
    vi.mocked(listCalls).mockResolvedValue({ items: [{ ...call, call_id: longCallId }] as any, next_cursor: null });
    render(<MemoryRouter initialEntries={['/calls']}><CallListPage /></MemoryRouter>);
    expect(await screen.findByRole('link', { name: longCallId })).toHaveAttribute('title', longCallId);
  });

  it('uses server-side task search and submits the selected task', async () => {
    vi.mocked(listTasks).mockResolvedValue({ items: [{
      task_id: 'task_1', customer_task_id: 'customer-1', name: '账务提醒',
    }] } as any);
    render(<MemoryRouter initialEntries={['/calls']}><CallListPage /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: '更多筛选⌄' }));
    fireEvent.change(screen.getByLabelText('所属任务'), { target: { value: '账务' } });
    await waitFor(() => expect(listTasks).toHaveBeenCalledWith({ search: '账务', limit: 50 }, expect.any(AbortSignal)));
    fireEvent.click(await screen.findByRole('option', { name: /账务提醒/ }));
    fireEvent.click(screen.getByRole('button', { name: '查询' }));
    await waitFor(() => expect(listCalls).toHaveBeenLastCalledWith(expect.objectContaining({
      task_id: 'task_1', result_code: '',
    }), expect.any(AbortSignal)));
  });

  it('restores pagination controls through browser history', async () => {
    vi.mocked(listCalls).mockResolvedValue({ items: [call] as any, next_cursor: 'next-page' });
    render(<MemoryRouter initialEntries={['/calls']}><HistoryControls /><CallListPage /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: '下一页' }));
    expect(await screen.findByText('每页 50 条 · 当前页 2')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '测试后退' }));
    expect(await screen.findByText('每页 50 条 · 当前页 1')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '上一页' })).toBeDisabled();
  });

  it('keeps transcript history available when telephony facts fail', async () => {
    vi.mocked(getCall).mockRejectedValue(new Error('Call unavailable'));
    render(<MemoryRouter initialEntries={['/calls?view=call_1']}><CallListPage /></MemoryRouter>);
    expect(await screen.findByText('你好')).toBeInTheDocument();
    expect(screen.getByText('Call unavailable')).toBeInTheDocument();
  });
});
