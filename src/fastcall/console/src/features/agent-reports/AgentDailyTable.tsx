import { Fragment, useState } from 'react';
import EmptyState from '../../components/ui/EmptyState';
import { DailyMetric } from '../../api/types';
import { formatCost, formatDuration, formatMs, formatNumber, formatPercent } from '../../utils/numbers';

function countValue(value: number, missing: number, total: number) {
  return total > 0 && missing === total ? '—' : formatNumber(value);
}

export default function AgentDailyTable({ items, showCosts = true }: { items: DailyMetric[]; showCosts?: boolean }) {
  const [expanded, setExpanded] = useState<string | null>(null);

  function toggleRow(date: string) {
    setExpanded(current => current === date ? null : date);
  }

  return <section className="panel agent-daily-panel">
    <div className="panel-head"><span className="panel-title">每日指标明细</span><span className="count">{items.length}</span><span className="panel-note">点击行展开 ASR / LLM / TTS 技术指标</span></div>
    {items.length === 0 || items.every(item => item.total_records === 0) ? <EmptyState>当前时间范围暂无通话技术记录</EmptyState> : <div className="table-scroll"><table className="data-table agent-daily-table"><thead><tr><th>日期</th><th className="number">记录 / 逻辑 Call</th><th className="number">语音信箱占比</th><th className="number">平均 Agent 会话</th><th className="number">平均轮次</th>{showCosts && <th className="number">成本 USD</th>}<th className="number">重试 / 重连</th><th>技术指标</th></tr></thead><tbody>{items.map(item => {
      const open = expanded === item.date;
      const noRecords = item.total_records === 0;
      const reconnects = item.total_records > 0 && (item.missing_asr_reconnect_records === item.total_records || item.missing_tts_reconnect_records === item.total_records)
        ? null : item.asr_reconnect_count + item.tts_reconnect_count;
      const technicalId = `daily-technical-${item.date}`;
      return <Fragment key={item.date}>
        <tr className={`agent-daily-row ${open ? 'expanded' : ''} ${noRecords ? 'empty' : ''}`} onClick={() => toggleRow(item.date)}>
          <td><div className="daily-date"><span>{item.date}</span>{noRecords && <small>无记录</small>}</div></td>
          <td className="number"><span className={noRecords ? 'null-value' : 'record-value'}>{formatNumber(item.total_records)}</span><span className="pair-separator">/</span><span className={noRecords ? 'null-value' : ''}>{formatNumber(item.logical_calls)}</span></td>
          <td className="number"><span className={item.voicemail_rate === null ? 'null-value' : ''}>{formatPercent(item.voicemail_rate)}</span></td>
          <td className="number"><span className={item.avg_duration_sec === null ? 'null-value' : 'mono'}>{formatDuration(item.avg_duration_sec)}</span></td>
          <td className="number"><span className={item.avg_dialogue_turns === null ? 'null-value' : ''}>{item.avg_dialogue_turns ?? '—'}</span></td>
          {showCosts && <td className="number"><span className={item.total_cost == null ? 'null-value' : 'cost-value'}>{formatCost(item.total_cost ?? null)}</span>{item.missing_cost_records ? <small className="block-note">缺失 {item.missing_cost_records} 条</small> : null}</td>}
          <td className="number"><span className={item.total_records > 0 && item.missing_llm_retry_records === item.total_records ? 'null-value' : ''}>{countValue(item.llm_retry_count, item.missing_llm_retry_records, item.total_records)}</span><span className="pair-separator">/</span><span className={reconnects === null ? 'null-value' : ''}>{formatNumber(reconnects)}</span></td>
          <td><button type="button" className={`agent-daily-group ${open ? 'open' : ''}`} aria-expanded={open} aria-controls={open ? technicalId : undefined} onClick={event => { event.stopPropagation(); toggleRow(item.date); }}>技术指标 <span className="agent-daily-chevron">{open ? '⌃' : '⌄'}</span></button></td>
        </tr>
        {open && <tr className="agent-daily-technical-row"><td colSpan={showCosts ? 8 : 7}><div className="agent-daily-technical" id={technicalId}>
          <div className="technical-heading"><div><span className="technical-eyebrow">PROVIDER LATENCY</span><strong>首字节时延分布</strong></div><span className="technical-sample">时延采样 {item.latency_sample_records} / {item.latency_total_records} 条记录{item.latency_truncated ? ' · 已截断' : ''}</span></div>
          <table className="agent-provider-table"><thead><tr><th>Provider</th><th className="number">平均 TTFB</th><th className="number">P50</th><th className="number">P80</th><th className="number">P95</th><th className="number">有效样本</th></tr></thead><tbody>{(['asr', 'llm', 'tts'] as const).map(name => <tr key={name}><td><span className={`provider-badge ${name}`}><i />{name.toUpperCase()}</span></td><td className="number">{formatMs(item.latency[name].avg_ms)}</td><td className="number">{formatMs(item.latency[name].p50_ms)}</td><td className="number">{formatMs(item.latency[name].p80_ms)}</td><td className="number">{formatMs(item.latency[name].p95_ms)}</td><td className="number">{formatNumber(item.latency[name].count)}</td></tr>)}</tbody></table>
        </div></td></tr>}
      </Fragment>;
    })}</tbody></table></div>}
    <div className="agent-daily-footer"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="12" cy="12" r="8.5" stroke="currentColor" strokeWidth="1.6"/><path d="M12 11v5M12 8h.01" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"/></svg><span>空值不按 0 处理；跨日唯一 Call 不累加。</span><span className="agent-daily-footer-hint">缺失指标显示为 —</span></div>
  </section>;
}
