import { FormEvent, useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import EmptyState from '../../components/ui/EmptyState';
import ErrorState from '../../components/ui/ErrorState';
import Pagination from '../../components/ui/Pagination';
import Select from '../../components/ui/Select';
import { formatDateTime, shortId } from '../../utils/datetime';
import { formatNumber } from '../../utils/numbers';
import { listApps } from '../apps/api';
import { RobotApp } from '../../api/types';
import { listTasks } from './api';
import { OutboundTask, TaskListResponse, TaskStatus } from './types';
import './tasks.css';

const statusLabels: Record<TaskStatus, string> = {
  draft: '草稿', scheduled: '已计划', running: '运行中', paused: '已暂停', completed: '已完成', cancelled: '已取消',
};

export function TaskStatusLabel({ status }: { status: TaskStatus }) {
  return <span className={`tasks-status tasks-status-${status}`}>{statusLabels[status] || status}</span>;
}

function progress(task: OutboundTask) {
  const stats = task.contact_statistics;
  const total = Object.values(stats).reduce((sum, value) => sum + value, 0);
  const finished = ['succeeded', 'failed', 'unknown', 'cancelled'].reduce((sum, key) => sum + (stats[key] || 0), 0);
  return { total, finished, percent: total ? Math.round(finished / total * 100) : 0 };
}

function TaskOverview({ tasks }: { tasks: OutboundTask[] }) {
  const values = tasks.map(progress);
  const totalContacts = values.reduce((sum, value) => sum + value.total, 0);
  const finishedContacts = values.reduce((sum, value) => sum + value.finished, 0);
  const averageCompletion = totalContacts ? Math.round(finishedContacts / totalContacts * 100) : 0;
  const running = tasks.filter(task => task.status === 'running').length;
  const scheduled = tasks.filter(task => task.status === 'scheduled').length;
  const activeCalls = tasks.reduce((sum, task) => sum + task.active_call_count, 0);
  const unknownCalls = tasks.reduce((sum, task) => sum + task.unknown_call_count, 0);
  const robotCount = new Set(tasks.flatMap(task => task.robot_app_id ? [task.robot_app_id] : [])).size;

  return <section className="task-overview" aria-label="当前页任务概览">
    <article className="overview-card overview-hero">
      <div className="overview-card-top"><span>当前页联系人进度</span><span className="overview-snapshot">PAGE SNAPSHOT</span></div>
      <div className="overview-value">{formatNumber(totalContacts)}<small>位联系人</small></div>
      <div className="overview-caption"><strong>{averageCompletion}%</strong> 已完成 · 共 {formatNumber(finishedContacts)} 位</div>
      <div className="overview-bars" aria-hidden="true">{values.slice(0, 12).map((value, index) => <i key={tasks[index].task_id} style={{ height: `${Math.max(value.percent, 4)}%` }} />)}</div>
    </article>
    <article className="overview-card"><div className="overview-card-top"><span>进行中的任务</span><span className="overview-icon"><svg viewBox="0 0 24 24" fill="none"><path d="M5 12h2l2-6 4 12 2-6h4" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"/></svg></span></div><div className="overview-value">{running}<small>/ {tasks.length}</small></div><div className="overview-caption"><strong>{scheduled} 个</strong> 已计划任务</div></article>
    <article className="overview-card"><div className="overview-card-top"><span>当前活动 Call</span><span className="overview-icon green"><svg viewBox="0 0 24 24" fill="none"><path d="M7.2 4.2 9.7 8 7.9 9.8c1.1 2.4 3 4.3 5.4 5.4l1.8-1.8 3.8 2.5-.7 3c-.2.8-.9 1.3-1.7 1.2C9.7 19.4 4 13.7 3.3 6.9c-.1-.8.4-1.5 1.2-1.7l2.7-1Z" stroke="currentColor" strokeWidth="1.6"/></svg></span></div><div className="overview-value">{formatNumber(activeCalls)}<small>路</small></div><div className="overview-caption"><strong>{robotCount} 个</strong> Robot 参与本页任务</div></article>
    <article className="overview-card"><div className="overview-card-top"><span>整体联系人完成率</span><span className="overview-icon orange"><svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="8" stroke="currentColor" strokeWidth="1.6"/><path d="m8.5 12 2.2 2.2 4.8-5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"/></svg></span></div><div className="overview-value">{averageCompletion}<small>%</small></div><div className="overview-caption"><strong className={unknownCalls ? 'orange' : ''}>{unknownCalls} 个</strong> UNKNOWN 需要关注</div></article>
  </section>;
}

export default function TaskListPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [result, setResult] = useState<TaskListResponse | null>(null);
  const [apps, setApps] = useState<RobotApp[]>([]);
  const [search, setSearch] = useState(searchParams.get('search') || '');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);
  const [previousCursors, setPreviousCursors] = useState<string[]>([]);
  const queryKey = searchParams.toString();

  useEffect(() => setSearch(searchParams.get('search') || ''), [queryKey]);
  useEffect(() => {
    listApps().then(value => setApps(value.items)).catch(() => setApps([]));
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setResult(null);
    setLoading(true);
    setError('');
    const values = Object.fromEntries(searchParams.entries());
    listTasks({ ...values, limit: 20 }, controller.signal)
      .then(setResult)
      .catch(err => {
        if (err.name !== 'AbortError') setError(err instanceof Error ? err.message : '任务加载失败');
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [queryKey, reload]);

  function changeFilters(values: Record<string, string>) {
    const next = new URLSearchParams(searchParams);
    next.delete('cursor');
    Object.entries(values).forEach(([key, value]) => value ? next.set(key, value) : next.delete(key));
    setPreviousCursors([]);
    setSearchParams(next);
  }

  function submitSearch(event: FormEvent) {
    event.preventDefault();
    changeFilters({ search: search.trim() });
  }

  function nextPage() {
    if (!result?.next_cursor) return;
    setPreviousCursors(stack => [...stack, searchParams.get('cursor') || '']);
    const next = new URLSearchParams(searchParams);
    next.set('cursor', result.next_cursor);
    setSearchParams(next);
  }

  function previousPage() {
    const target = previousCursors[previousCursors.length - 1];
    if (target === undefined) return;
    setPreviousCursors(stack => stack.slice(0, -1));
    const next = new URLSearchParams(searchParams);
    if (target) next.set('cursor', target); else next.delete('cursor');
    setSearchParams(next);
  }

  const tasks = result?.items || [];
  return <div className="page tasks-page">
    <section className="heading"><div><div className="page-eyebrow">OUTBOUND OPERATIONS</div><h1>外呼任务</h1><p>编排、监控并优化每一次智能对话。</p></div><div className="heading-actions"><button className="button refresh-button" aria-label="刷新任务" onClick={() => setReload(value => value + 1)}><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M20 7v5h-5M4 17v-5h5" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"/><path d="M18.2 12a6.5 6.5 0 0 0-11-4.5L4 12M5.8 12a6.5 6.5 0 0 0 11 4.5L20 12" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round"/></svg>刷新</button><Link className="button primary" to="/tasks/new"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 5v14M5 12h14" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"/></svg>新建任务</Link></div></section>
    {result && tasks.length > 0 && <TaskOverview tasks={tasks} />}
    <form className="tasks-filterbar" onSubmit={submitSearch}>
      <div className="tasks-search"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="11" cy="11" r="6.5" stroke="currentColor" strokeWidth="1.7"/><path d="m16 16 4 4" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round"/></svg><input className="search-input" type="search" aria-label="搜索任务" placeholder="搜索任务名称或客户任务 ID" value={search} onChange={event => setSearch(event.target.value)} /></div>
      <Select ariaLabel="任务状态" value={searchParams.get('status') || ''} onChange={value => changeFilters({ status: value })} options={[{ value: '', label: '全部状态' }, ...Object.entries(statusLabels).map(([value, label]) => ({ value, label }))]} />
      <Select ariaLabel="Robot 筛选" value={searchParams.get('robot_app_id') || ''} onChange={value => changeFilters({ robot_app_id: value })} options={[{ value: '', label: '全部 Robot' }, ...apps.map(app => ({ value: app.app_id, label: app.name }))]} />
      <button className="button" type="submit">查询</button>
      <span className="filter-note">筛选条件将随分页保持</span>
    </form>
    {error && <ErrorState message={error} onRetry={() => setReload(value => value + 1)} />}
    <section className="panel tasks-panel">
      <div className="panel-head"><span className="panel-title">任务列表</span><span className="count">{tasks.length}</span><span className="panel-note">当前页 · 按创建时间倒序</span></div>
      {loading ? <EmptyState>正在加载任务…</EmptyState> : tasks.length === 0 ? <EmptyState>暂无匹配的外呼任务</EmptyState> : <div className="table-scroll"><table className="data-table tasks-table"><thead><tr><th>任务</th><th>状态</th><th>联系人进度</th><th className="number">活动 Call</th><th className="number">UNKNOWN</th><th>Robot</th><th>开始时间</th><th>操作</th></tr></thead><tbody>{tasks.map(task => {
        const value = progress(task);
        return <tr key={task.task_id}><td><Link className="primary-cell tasks-link" to={`/tasks/${task.task_id}`}>{task.name}</Link><div className="secondary-cell mono">{task.customer_task_id}</div></td><td><TaskStatusLabel status={task.status} /></td><td><div className="task-progress-copy"><span>{formatNumber(value.finished)} / {formatNumber(value.total)}</span><strong>{value.percent}%</strong></div><div className="progress-track" aria-label={`完成 ${value.percent}%`}><span style={{ width: `${value.percent}%` }} /></div></td><td className={`number ${task.active_call_count ? 'active-call-count' : ''}`}>{task.active_call_count || '—'}</td><td className={`number ${task.unknown_call_count ? 'warn' : ''}`}>{task.unknown_call_count || '—'}</td><td><div>{task.robot_name || '—'}</div><div className="secondary-cell mono" title={task.robot_version_id || undefined}>{shortId(task.robot_version_id, 10)}</div></td><td><div>{formatDateTime(task.started_at || task.scheduled_start_at)}</div><div className="secondary-cell">{task.timezone}</div></td><td><Link className="link task-view-link" to={`/tasks/${task.task_id}`}>查看<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="m9 5 7 7-7 7" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"/></svg></Link></td></tr>;
      })}</tbody></table></div>}
      <Pagination note="每页 20 条 · 使用稳定游标分页" hasPrevious={previousCursors.length > 0} hasNext={Boolean(result?.next_cursor)} onPrevious={previousPage} onNext={nextPage} />
    </section>
  </div>;
}
