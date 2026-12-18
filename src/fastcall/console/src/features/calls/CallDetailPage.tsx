import { useParams, useSearchParams } from 'react-router-dom';
import CallDetailContent from './CallDetailContent';
import './calls.css';

function safeReturnTo(value: string | null) {
  if (!value) return '/calls';
  try {
    const target = new URL(value, window.location.origin);
    if (target.origin !== window.location.origin || target.pathname !== '/calls') return '/calls';
    return `${target.pathname}${target.search}`;
  } catch {
    return '/calls';
  }
}

export default function CallDetailPage({ role = 'owner' }: { role?: string }) {
  const { callId = '' } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();

  function selectRecord(recordId: number) {
    const next = new URLSearchParams(searchParams);
    next.set('record', String(recordId));
    setSearchParams(next);
  }

  return <div className="page calls-page"><CallDetailContent
    callId={callId}
    role={role}
    from={searchParams.get('from') || 'calls'}
    returnTo={safeReturnTo(searchParams.get('return_to'))}
    requestedRecord={searchParams.get('record') || ''}
    onRecordChange={selectRecord}
  /></div>;
}
