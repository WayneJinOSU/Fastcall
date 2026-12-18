import { FormEvent, useEffect, useState } from 'react';
import { Link, useLocation, useSearchParams } from 'react-router-dom';
import EmptyState from '../../components/ui/EmptyState';
import ErrorState from '../../components/ui/ErrorState';
import Modal from '../../components/ui/Modal';
import Select from '../../components/ui/Select';
import { formatDuration } from '../../utils/numbers';
import CallDetailContent from './CallDetailContent';
import TaskCombobox, { TaskSelection } from './TaskCombobox';
import { listCalls } from './api';
import { CallHistoryResponse } from './types';
import { CALL_RESULT_LABELS, CALL_STATUS_LABELS, callResultLabel, callStatusLabel } from './types';
import './calls.css';

function historyTime(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hour12: false,
  }).format(date);
}

export default function CallListPage({ role = 'owner' }: { role?: string }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const [result, setResult] = useState<CallHistoryResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);
  const [callInput, setCallInput] = useState(searchParams.get('call_id') || '');
  const [statusInput, setStatusInput] = useState(searchParams.get('status') || '');
  const [timeInput, setTimeInput] = useState(searchParams.get('time') || '7d');
  const [startInput, setStartInput] = useState('');
  const [endInput, setEndInput] = useState('');
  const [resultInput, setResultInput] = useState(searchParams.get('result_code') || '');
  const [taskInput, setTaskInput] = useState<TaskSelection | null>(null);
  const [moreOpen, setMoreOpen] = useState(Boolean(searchParams.get('task_id') || searchParams.get('result_code')));
  const location = useLocation();
  const locationState = location.state as { callPrevious?: string[] } | null;
  const pageHistory = locationState?.callPrevious ?? [];
  const viewId = searchParams.get('view') || '';

  useEffect(() => {
    setCallInput(searchParams.get('call_id') || '');
    setStatusInput(searchParams.get('status') || '');
    setResultInput(searchParams.get('result_code') || '');
    const time = searchParams.get('time') || '7d';
    setTimeInput(time);
    if (time === 'custom') {
      const toLocal = (value: string) => {
        const date = new Date(value);
        if (Number.isNaN(date.getTime())) return '';
        return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
      };
      setStartInput(toLocal(searchParams.get('start_at') || ''));
      setEndInput(toLocal(searchParams.get('end_at') || ''));
    }
    const taskId = searchParams.get('task_id');
    setTaskInput(taskId ? {
      task_id: taskId, name: searchParams.get('task_name') || taskId,
    } : null);
    setMoreOpen(Boolean(taskId || searchParams.get('result_code')));
  }, [searchParams]);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    listCalls({
      call_id: searchParams.get('call_id') || '',
      task_id: searchParams.get('task_id') || '',
      status: searchParams.get('status') || '',
      result_code: searchParams.get('result_code') || '',
      start_at: searchParams.get('start_at') || '',
      end_at: searchParams.get('end_at') || '',
      cursor: searchParams.get('cursor') || '',
      limit: 50,
    }, controller.signal).then(setResult).catch(err => {
      if (err.name !== 'AbortError') setError(err instanceof Error ? err.message : '通话记录加载失败');
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [searchParams, reload]);

  function applyFilters(event: FormEvent) {
    event.preventDefault();
    const next = new URLSearchParams();
    if (callInput.trim()) next.set('call_id', callInput.trim());
    if (statusInput) next.set('status', statusInput);
    if (resultInput) next.set('result_code', resultInput);
    if (taskInput) {
      next.set('task_id', taskInput.task_id);
      next.set('task_name', taskInput.name);
    }
    next.set('time', timeInput);
    if (!callInput.trim() && timeInput !== 'all') {
      const end = new Date();
      let start = new Date(end.getTime() - 7 * 24 * 60 * 60 * 1000);
      if (timeInput === 'today') start = new Date(end.getFullYear(), end.getMonth(), end.getDate());
      if (timeInput === 'custom') {
        if (!startInput || !endInput || new Date(startInput) >= new Date(endInput)) {
          setError('自定义开始时间必须早于结束时间');
          return;
        }
        start = new Date(startInput);
        next.set('end_at', new Date(endInput).toISOString());
      } else {
        next.set('end_at', end.toISOString());
      }
      next.set('start_at', start.toISOString());
    }
    setSearchParams(next, { state: {} });
  }

  function resetFilters() {
    setCallInput('');
    setStatusInput('');
    setTimeInput('7d');
    setStartInput('');
    setEndInput('');
    setResultInput('');
    setTaskInput(null);
    setSearchParams(new URLSearchParams(), { state: {} });
  }

  function openCall(callId: string) {
    const next = new URLSearchParams(searchParams);
    next.set('view', callId);
    setSearchParams(next, { state: location.state });
  }

  function closeCall() {
    const next = new URLSearchParams(searchParams);
    next.delete('view');
    setSearchParams(next, { state: location.state });
  }

  function page(cursor: string | null) {
    const current = searchParams.get('cursor');
    const stack = [...pageHistory];
    if (cursor) {
      stack.push(current || '');
    } else {
      cursor = stack.pop() || null;
    }
    const next = new URLSearchParams(searchParams);
    if (cursor) next.set('cursor', cursor);
    else next.delete('cursor');
    setSearchParams(next, { state: { ...locationState, callPrevious: stack } });
  }

  const listReturn = new URLSearchParams(searchParams);
  listReturn.delete('view');
  const fullPath = viewId
    ? `/calls/${viewId}?from=calls&return_to=${encodeURIComponent(`/calls?${listReturn.toString()}`)}`
    : '';
  const items = result?.items || [];

  return <div className="page call-history-page">
    <section className="heading"><div><h1>通话记录</h1><p>查询当前 Tenant 的历史通话，点击记录快速查看</p></div></section>
    <form className="panel call-search" onSubmit={applyFilters}>
      <div className="call-search-main">
        <label>Call ID（精确匹配）<input aria-label="Call ID" value={callInput} onChange={event => setCallInput(event.target.value)} placeholder="输入完整 Call ID" /></label>
        <label>记录时间<Select ariaLabel="记录时间" value={timeInput} onChange={setTimeInput} options={[{ value: '7d', label: '最近 7 天' }, { value: 'today', label: '今天' }, { value: 'all', label: '全部时间' }, { value: 'custom', label: '自定义时间' }]} /></label>
        <label>当前状态<Select ariaLabel="当前状态" value={statusInput} onChange={setStatusInput} options={[{ value: '', label: '全部状态' }, ...Object.entries(CALL_STATUS_LABELS).map(([value, label]) => ({ value, label }))]} /></label>
        <button type="button" className="button" onClick={() => setMoreOpen(value => !value)}>{moreOpen ? '收起筛选⌃' : '更多筛选⌄'}</button>
        <button className="button primary" type="submit">查询</button>
        <button className="button" type="button" onClick={resetFilters}>重置</button>
      </div>
      {timeInput === 'custom' && <div className="call-search-custom"><label>开始时间<input aria-label="开始时间" type="datetime-local" value={startInput} onChange={event => setStartInput(event.target.value)} /></label><label>结束时间<input aria-label="结束时间" type="datetime-local" value={endInput} onChange={event => setEndInput(event.target.value)} /></label></div>}
      {moreOpen && <div className="call-search-more"><TaskCombobox value={taskInput} onChange={setTaskInput} /><label>结束结果<Select ariaLabel="结束结果" value={resultInput} onChange={setResultInput} options={[{ value: '', label: '全部结果' }, ...Object.entries(CALL_RESULT_LABELS).map(([value, label]) => ({ value, label }))]} /></label></div>}
    </form>
    {error && <div className="alert error" role="alert">{error}</div>}
    <section className="panel">
      {loading && !result ? <EmptyState>正在加载通话记录…</EmptyState> : error && !result ? <ErrorState message={error} onRetry={() => setReload(value => value + 1)} /> : !items.length ? <EmptyState>没有找到符合条件的通话</EmptyState> : <div className="table-scroll"><table className="data-table call-history-table"><thead><tr><th>Call ID</th><th>任务名称</th><th>状态 / 结果</th><th>记录时间</th><th>总时长</th></tr></thead><tbody>{items.map(call => <tr key={call.call_id} tabIndex={0} onClick={() => openCall(call.call_id)} onKeyDown={event => { if (event.key === 'Enter') openCall(call.call_id); }}><td><Link className="link mono" title={call.call_id} to={`/calls?${new URLSearchParams({ ...Object.fromEntries(searchParams), view: call.call_id }).toString()}`} onClick={event => event.stopPropagation()}>{call.call_id}</Link></td><td>{call.task_name || call.task_id}</td><td><span className={`call-state state-${call.status}`}>{callStatusLabel(call.status)}</span><small>{callResultLabel(call.result_code)}</small></td><td>{historyTime(call.created_at)}</td><td>{formatDuration(call.duration_sec)}</td></tr>)}</tbody></table></div>}
      <div className="call-pagination"><span>每页 50 条 · 当前页 {pageHistory.length + 1}</span><button className="button" disabled={!pageHistory.length} onClick={() => page(null)}>上一页</button><button className="button" disabled={!result?.next_cursor} onClick={() => page(result?.next_cursor || null)}>下一页</button></div>
    </section>
    {viewId && <Modal titleId="call-quick-view-title" title="通话详情" variant="drawer" onClose={closeCall}><CallDetailContent callId={viewId} role={role} drawer fullPath={fullPath} requestedRecord="" onRecordChange={() => {}} /></Modal>}
  </div>;
}
