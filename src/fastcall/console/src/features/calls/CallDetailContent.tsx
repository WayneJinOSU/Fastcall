import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ApiError } from '../../api/client';
import { getAgentRecord, listAgentRecords } from '../../api/agentRecords';
import { AgentTechnicalRecordDetail, AgentTechnicalRecordListItem, OutboundCall } from '../../api/types';
import EmptyState from '../../components/ui/EmptyState';
import ErrorState from '../../components/ui/ErrorState';
import { formatDateTime } from '../../utils/datetime';
import { formatDuration, formatNumber } from '../../utils/numbers';
import AgentRecordPanel from './AgentRecordPanel';
import TelephonyFacts from './TelephonyFacts';
import { getCall, getTranscriptHistory } from './api';
import { CallTranscriptHistory } from './types';
import { callResultLabel, callStatusLabel } from './types';

interface Props {
  callId: string;
  role?: string;
  from?: string;
  returnTo?: string;
  drawer?: boolean;
  fullPath?: string;
  requestedRecord?: string;
  onRecordChange: (recordId: number) => void;
}

export default function CallDetailContent({
  callId, role = 'owner', from = 'calls', returnTo = '/calls', drawer = false,
  fullPath = '', requestedRecord = '', onRecordChange,
}: Props) {
  const [call, setCall] = useState<OutboundCall | null>(null);
  const [callLoading, setCallLoading] = useState(true);
  const [callError, setCallError] = useState('');
  const [callReload, setCallReload] = useState(0);
  const [records, setRecords] = useState<AgentTechnicalRecordListItem[]>([]);
  const [recordsLoading, setRecordsLoading] = useState(true);
  const [recordsError, setRecordsError] = useState('');
  const [recordsReload, setRecordsReload] = useState(0);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [detail, setDetail] = useState<AgentTechnicalRecordDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState('');
  const [history, setHistory] = useState<CallTranscriptHistory | null>(null);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [historyError, setHistoryError] = useState('');
  const [historyReload, setHistoryReload] = useState(0);
  const [techOpen, setTechOpen] = useState(false);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setCall(null);
    setCallLoading(true);
    setCallError('');
    getCall(callId, controller.signal).then(setCall).catch(err => {
      if (err.name !== 'AbortError') {
        setCall(null);
        setCallError(err instanceof Error ? err.message : 'Call 加载失败');
      }
    }).finally(() => {
      if (!controller.signal.aborted) setCallLoading(false);
    });
    return () => controller.abort();
  }, [callId, callReload]);

  useEffect(() => {
    const controller = new AbortController();
    setRecords([]);
    setSelectedId(null);
    setDetail(null);
    setRecordsLoading(true);
    setRecordsError('');
    listAgentRecords({ source: 'all', call_uuid: callId, limit: 200 }, controller.signal)
      .then(result => setRecords(result.items))
      .catch(err => {
        if (err.name !== 'AbortError') {
          setRecords([]);
          setSelectedId(null);
          setDetail(null);
          setRecordsError(err instanceof Error ? err.message : 'Agent 技术数据暂不可用');
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setRecordsLoading(false);
      });
    return () => controller.abort();
  }, [callId, recordsReload]);

  useEffect(() => {
    if (!records.length) {
      setSelectedId(null);
      return;
    }
    const requested = Number(requestedRecord);
    const matched = records.find(item => item.record_id === requested);
    setSelectedId(matched?.record_id || records[0].record_id);
  }, [records, requestedRecord]);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      return;
    }
    const controller = new AbortController();
    setDetail(null);
    setDetailLoading(true);
    setDetailError('');
    getAgentRecord(selectedId, controller.signal).then(setDetail).catch(err => {
      if (err.name !== 'AbortError') setDetailError(err instanceof Error ? err.message : '记录详情加载失败');
    }).finally(() => {
      if (!controller.signal.aborted) setDetailLoading(false);
    });
    return () => controller.abort();
  }, [selectedId, recordsReload]);

  useEffect(() => {
    const controller = new AbortController();
    setHistory(null);
    setHistoryLoading(true);
    setHistoryError('');
    getTranscriptHistory(callId, controller.signal).then(setHistory).catch(err => {
      if (err.name !== 'AbortError') {
        setHistoryError(
          err instanceof ApiError && err.code === 'CONSOLE_FORBIDDEN'
            ? '当前角色无权查看原始对话'
            : err instanceof Error ? err.message : '历史对话加载失败',
        );
      }
    }).finally(() => {
      if (!controller.signal.aborted) setHistoryLoading(false);
    });
    return () => controller.abort();
  }, [callId, historyReload]);

  useEffect(() => {
    if (callError || recordsError || detailError) setTechOpen(true);
  }, [callError, recordsError, detailError]);

  const backTo = from === 'reports'
    ? '/reports/agent'
    : from === 'calls'
      ? returnTo
      : call?.task_id ? `/tasks/${call.task_id}` : '/tasks';
  const backLabel = from === 'reports'
    ? '返回 Agent 技术报表'
    : from === 'calls' ? '返回通话记录' : call?.task_id ? '返回任务详情' : '返回任务列表';

  function selectRecord(recordId: number) {
    setSelectedId(recordId);
    onRecordChange(recordId);
  }

  async function copyCallId() {
    try {
      await navigator.clipboard.writeText(callId);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  return <div className={drawer ? 'call-detail-content drawer-content' : 'call-detail-content'}>
    {!drawer && <Link className="back-link" to={backTo}>← {backLabel}</Link>}
    <section className="call-header">
      <div className="call-title"><h1 className="mono">{callId}</h1><button className="button small" onClick={() => void copyCallId()}>{copied ? '已复制' : '复制'}</button>{call && <><span className="result-badge">{callStatusLabel(call.status)}</span>{call.result_code && <span className="subtle-badge">{callResultLabel(call.result_code)}</span>}</>}</div>
      {call?.failure_code && <div className="call-failure">失败原因：{call.failure_code}{call.termination_reason ? ` / ${call.termination_reason}` : ''}</div>}
    </section>
    {call && <div className="call-context-strip"><strong>{call.task_id}</strong><span>第 {call.call_no} 次呼叫</span><span>{formatDateTime(call.created_at, true)} 记录</span><span>呼叫 {formatDuration(call.duration_sec)}</span>{detail && <span>Agent {formatDuration(detail.task_duration_sec)} / {formatNumber(detail.llm_dialogue_turns)} 轮</span>}</div>}
    <section className="panel history-panel">
      <div className="panel-head"><span className="panel-title">历史对话</span><button className="icon-link" aria-label="刷新历史对话" onClick={() => setHistoryReload(value => value + 1)}>刷新</button></div>
      {historyLoading ? <EmptyState>正在加载历史对话…</EmptyState> : historyError ? <ErrorState message={historyError} onRetry={() => setHistoryReload(value => value + 1)} /> : !history?.messages.length ? <EmptyState>暂无历史对话，可能尚未落库或没有有效对话</EmptyState> : <>
        {history.truncated && <div className="alert warning">内容较多，当前仅展示部分记录</div>}
        <div className="transcript-list">{history.messages.map((message, index) => <div className={`transcript-message ${message.role}`} key={`${message.timestamp ?? 'none'}-${index}`}><span className="transcript-role">{message.role === 'user' ? '用户' : 'Robot'}</span><div className="transcript-bubble">{message.content}</div><time>{message.timestamp === null ? '—' : formatDateTime(new Date(message.timestamp).toISOString(), true)}</time></div>)}</div>
      </>}
    </section>
    <details className="panel technical-details" open={techOpen} onToggle={event => setTechOpen(event.currentTarget.open)}>
      <summary>技术详情 <span>电话事实、时间线、Agent 模型{role === 'owner' ? '、成本' : ''}与记录元数据</span></summary>
      <div className="call-grid">
        <div>{callLoading ? <section className="panel"><EmptyState>正在加载电话事实…</EmptyState></section> : callError ? <ErrorState message={callError} onRetry={() => setCallReload(value => value + 1)} /> : call ? <TelephonyFacts call={call} /> : <EmptyState>暂无电话事实</EmptyState>}</div>
        <AgentRecordPanel showCosts={role === 'owner'} records={records} listLoading={recordsLoading} listError={recordsError} selectedId={selectedId} detail={detail} detailLoading={detailLoading} detailError={detailError} notice={requestedRecord && !records.some(item => String(item.record_id) === requestedRecord) ? '指定记录不可用，已选择首条可用记录。' : ''} onSelect={selectRecord} onRetry={() => setRecordsReload(value => value + 1)} />
      </div>
    </details>
    {drawer && fullPath && <Link className="button primary full-detail-link" to={fullPath}>查看完整详情</Link>}
  </div>;
}
