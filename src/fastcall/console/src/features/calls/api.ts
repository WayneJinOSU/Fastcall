import { api } from '../../api/client';
import { OutboundCall } from '../../api/types';
import { CallHistoryResponse, CallTranscriptHistory } from './types';

export interface CallHistoryQuery {
  call_id?: string;
  task_id?: string;
  status?: string;
  result_code?: string;
  start_at?: string;
  end_at?: string;
  cursor?: string;
  limit?: number;
}

export function listCalls(query: CallHistoryQuery, signal?: AbortSignal) {
  const params = new URLSearchParams();
  Object.entries(query).forEach(([key, value]) => {
    if (value !== undefined && value !== '') params.set(key, String(value));
  });
  return api<CallHistoryResponse>(`/calls?${params.toString()}`, { signal });
}

export function getTranscriptHistory(callId: string, signal?: AbortSignal) {
  return api<CallTranscriptHistory>(`/calls/${callId}/transcripts`, { signal });
}

export function getCall(callId: string, signal?: AbortSignal) {
  return api<OutboundCall>(`/calls/${callId}`, { signal });
}
