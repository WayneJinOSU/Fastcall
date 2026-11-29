import { AgentFacets } from '../../api/types';
import Select from '../../components/ui/Select';
import DateTimeRangePicker from './DateTimeRangePicker';

interface Props {
  range: string;
  startAt?: string;
  endAt?: string;
  robotCode: string;
  botMode: string;
  facets: AgentFacets;
  onChange: (values: Record<string, string>) => void;
  onReset: () => void;
}

export default function AgentReportFilters({ range, startAt, endAt, robotCode, botMode, facets, onChange, onReset }: Props) {
  return <div className="agent-reports-filterbar"><DateTimeRangePicker range={range} startAt={startAt} endAt={endAt} onApply={value => onChange(value as unknown as Record<string, string>)} /><Select ariaLabel="Robot" value={robotCode} onChange={value => onChange({ robot_code: value })} options={[{ value: '', label: '全部 Robot' }, ...facets.robot_codes.map(code => ({ value: code, label: code }))]} /><Select ariaLabel="Bot 模式" value={botMode} onChange={value => onChange({ bot_mode: value })} options={[{ value: '', label: '全部模式' }, ...facets.bot_modes.map(mode => ({ value: mode, label: mode }))]} /><button className="button" onClick={onReset}>重置</button></div>;
}
