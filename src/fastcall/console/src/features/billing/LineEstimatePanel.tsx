import { FormEvent, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import EmptyState from '../../components/ui/EmptyState';
import ErrorState from '../../components/ui/ErrorState';
import Modal from '../../components/ui/Modal';
import { getLineCostEstimates, LineCostEstimate, recalculateLineCost } from './api';

const statusLabels: Record<string, string> = {
  estimated: '已估算', fact_pending: '待事实', rate_required: '缺成本费率',
  stale: '待重算', exception: '异常', not_applicable: '无需估算',
};
const reasonLabels: Record<string, string> = {
  SUPPLIER_COST_RATE_REQUIRED: '请补充对应线路成本费率',
  COMMUNICATION_FACT_CHANGED: '通信事实已变化，请人工重算',
  COMMUNICATION_END_REQUIRED: '缺少通信结束时间',
  ANSWER_FACT_REQUIRED: '缺少可靠接听事实',
  ESTIMATION_TEMPORARY_ERROR: '临时计算失败，将自动重试',
};

export default function LineEstimatePanel({ period, onChanged }: { period: string; onChanged: () => void }) {
  const [items, setItems] = useState<LineCostEstimate[]>([]);
  const [total, setTotal] = useState(0);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [cursor, setCursor] = useState<string | undefined>();
  const [history, setHistory] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState<LineCostEstimate | null>(null);
  const [reason, setReason] = useState('');
  const [saving, setSaving] = useState(false);
  const [submitError, setSubmitError] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    getLineCostEstimates(period, cursor, 20, controller.signal).then(result => {
      setItems(result.items);
      setTotal(result.total);
      setNextCursor(result.next_cursor);
    }).catch(reason => {
      if (reason.name !== 'AbortError') setError(reason instanceof Error ? reason.message : '线路估算加载失败');
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [period, cursor]);

  useEffect(() => {
    setCursor(undefined);
    setHistory([]);
    setItems([]);
  }, [period]);

  function nextPage() {
    if (!nextCursor) return;
    setHistory(current => [...current, cursor || '']);
    setCursor(nextCursor);
  }

  function previousPage() {
    const previous = history[history.length - 1];
    setHistory(current => current.slice(0, -1));
    setCursor(previous || undefined);
  }

  async function recalculate(event: FormEvent) {
    event.preventDefault();
    if (!selected) return;
    setSaving(true);
    setSubmitError('');
    try {
      await recalculateLineCost(selected.call_id, selected.revision, reason);
      const result = await getLineCostEstimates(period, cursor, 20);
      setItems(result.items);
      setTotal(result.total);
      setNextCursor(result.next_cursor);
      setSelected(null);
      setReason('');
      onChanged();
    } catch (reason) {
      setSubmitError(reason instanceof Error ? reason.message : '线路估算重算失败');
    } finally {
      setSaving(false);
    }
  }

  return <section className="panel billing-list-panel">
    <div className="panel-head"><span className="panel-title">线路估算</span><span className="count">按供应商最低时长与计费步长计算</span></div>
    {error && <ErrorState message={error} />}
    {loading && items.length === 0 ? <EmptyState>正在加载线路估算…</EmptyState> : items.length === 0 ? <EmptyState>当前账期没有线路估算记录</EmptyState> : <div className="table-scroll"><table className="data-table call-history-table line-estimate-table"><thead><tr><th>Call ID</th><th>状态</th><th className="number">实际 / 计费秒数</th><th className="number">分钟成本</th><th className="number">接通费</th><th className="number">估算金额</th><th>操作</th></tr></thead><tbody>
      {items.map(item => <tr key={item.call_id}><td><Link className="link mono" to={`/calls/${item.call_id}`}>{item.call_id}</Link></td><td><span className={`call-state billing-status ${item.status}`}>{statusLabels[item.status] || item.status}</span>{item.reason_code && <small>{reasonLabels[item.reason_code] || item.reason_code}</small>}{item.next_attempt_at && <small>下次重试：{new Date(item.next_attempt_at).toLocaleString()}</small>}</td><td className="number">{item.actual_seconds ?? '—'} / {item.charged_seconds ?? '—'}</td><td className="number">{item.unit_cost_per_minute || '—'}</td><td className="number">{item.connection_fee || '—'}</td><td className="number">{item.amount === null ? '—' : `${item.currency || ''} ${item.amount}`}</td><td><button className="button small" onClick={() => { setSelected(item); setReason(''); setSubmitError(''); }}>重算</button></td></tr>)}
    </tbody></table></div>}
    <div className="call-pagination"><span>共 {total} 条 · 第 {history.length + 1} 页</span><button className="button" disabled={!history.length} onClick={previousPage}>上一页</button><button className="button" disabled={!nextCursor} onClick={nextPage}>下一页</button></div>
    {selected && <Modal titleId="line-cost-recalculate-title" title="重算线路估算" onClose={() => setSelected(null)} onSubmit={recalculate} closeDisabled={saving}>
      {submitError && <ErrorState message={submitError} />}
      <p className="description mono">{selected.call_id}</p>
      <p className="description">当前 revision {selected.revision}。重算会使用通话时间匹配的供应商成本费率。</p>
      <label className="field-label" htmlFor="line-cost-reason">重算原因</label>
      <textarea id="line-cost-reason" aria-label="重算原因" required rows={3} value={reason} onChange={event => setReason(event.target.value)} placeholder="例如：修正供应商最低计费规则" />
      <div className="modal-actions"><button type="button" className="button" onClick={() => setSelected(null)} disabled={saving}>取消</button><button className="button primary" disabled={saving || !reason.trim()}>确认重算</button></div>
    </Modal>}
  </section>;
}
