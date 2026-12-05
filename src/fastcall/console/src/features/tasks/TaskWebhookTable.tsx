import { useCallback, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import Select from '../../components/ui/Select';
import EmptyState from '../../components/ui/EmptyState';
import ErrorState from '../../components/ui/ErrorState';
import { api } from '../../api/client';

interface Delivery {
  delivery_id: string;
  event_type: string;
  event_id: string;
  endpoint_url: string;
  status: string;
  attempt_count: number;
  last_http_status: number | null;
  last_error: string | null;
  analysis_status: string;
  next_delivery_at: string | null;
  delivered_at: string | null;
}

export default function TaskWebhookTable({ taskId }: { taskId: string }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const status = searchParams.get('delivery_status') || '';
  const [items, setItems] = useState<Delivery[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);

  const load = useCallback(() => {
    setLoading(true);
    const suffix = status ? `?status=${status}` : '';
    api<{ items: Delivery[] }>(`/outbound-tasks/${taskId}/webhook-deliveries${suffix}`)
      .then(result => setItems(result.items))
      .catch(err => setError(err instanceof Error ? err.message : '投递记录加载失败'))
      .finally(() => setLoading(false));
  }, [taskId, status, reload]);

  useEffect(() => { load(); }, [load]);

  async function reset(deliveryId: string) {
    if (!window.confirm('将沿用原 Event ID 与原内容重新投递，接收端应按 Event ID 幂等。确认重新投递？')) return;
    try {
      await api(`/webhook-deliveries/${deliveryId}/reset`, { method: 'POST' });
      setReload(value => value + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : '重新投递失败');
    }
  }

  return <section className="panel tab-panel"><div className="panel-head"><span className="panel-title">回调投递</span><span className="count">{items.length}</span><div className="inline-filters"><Select ariaLabel="投递状态" value={status} onChange={value => { const next = new URLSearchParams(searchParams); if (value) next.set('delivery_status', value); else next.delete('delivery_status'); setSearchParams(next); }} options={[{ value: '', label: '全部状态' }, { value: 'delivered', label: '已送达' }, { value: 'pending', label: '待投递/重试' }, { value: 'failed', label: '最终失败' }, { value: 'cancelled', label: '已取消' }]} /></div></div>
    {error && <ErrorState message={error} onRetry={() => setReload(value => value + 1)} />}
    {loading ? <EmptyState>正在加载投递记录…</EmptyState> : items.length === 0 ? <EmptyState>暂无回调投递记录</EmptyState> : <div className="table-scroll"><table className="data-table"><thead><tr><th>事件</th><th>回调地址</th><th>状态</th><th>尝试</th><th>HTTP</th><th>分析</th><th>最近错误</th><th>操作</th></tr></thead><tbody>
      {items.map(item => <tr key={item.delivery_id}><td>{item.event_type}</td><td className="mono">{new URL(item.endpoint_url).host}</td><td>{item.status}</td><td>{item.attempt_count}</td><td>{item.last_http_status || '—'}</td><td>{item.analysis_status}</td><td>{item.last_error || '—'}</td><td>{item.status === 'failed' && <button className="action" onClick={() => void reset(item.delivery_id)}>重新投递</button>}</td></tr>)}
    </tbody></table></div>}
  </section>;
}
