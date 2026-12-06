import { OutboundCall } from '../../api/types';

export interface CallHistoryItem extends OutboundCall {
  task_name?: string;
  customer_task_id?: string;
}

export interface CallHistoryResponse {
  items: CallHistoryItem[];
  next_cursor: string | null;
}

export interface TranscriptMessage {
  role: 'user' | 'assistant';
  content: string;
  timestamp: number | null;
}

export interface CallTranscriptHistory {
  call_uuid: string;
  messages: TranscriptMessage[];
  transcript_count: number;
  message_count: number;
  truncated: boolean;
}

export const CALL_STATUS_LABELS: Record<string, string> = {
  reserved: '已预留', dialing: '拨号中', ringing: '振铃中', answered: '已接听',
  talking: '通话中', checking: '核查中', unknown: '待核查', succeeded: '已完成',
  failed: '失败', cancelled: '已取消',
};

export const CALL_RESULT_LABELS: Record<string, string> = {
  NO_ANSWER: '无人接听', USER_BUSY: '用户忙', TEMPORARY_NETWORK_FAILURE: '网络异常',
  CALL_REJECTED: '呼叫被拒', INVALID_NUMBER: '无效号码', UNALLOCATED_NUMBER: '空号',
  USER_HANGUP: '用户挂断', VOICEMAIL: '语音留言',
  ORIGINATE_RESULT_UNKNOWN: '拨号结果未知', CONFIRMED_NOT_DIALED: '确认未拨号',
  CALL_CHECK_TIMEOUT: '核查超时', AGENT_READY_TIMEOUT: 'Agent 准备超时',
  MEDIA_CONNECTION_TIMEOUT: '媒体连接超时', MEDIA_BACKPRESSURE_OVERFLOW: '媒体背压溢出',
  AI_PROVIDER_FAILED: 'AI 服务异常',
};

export function callStatusLabel(value: string) {
  return CALL_STATUS_LABELS[value] || value;
}

export function callResultLabel(value: string | null) {
  return value ? CALL_RESULT_LABELS[value] || value : '—';
}
