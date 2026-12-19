import { CSSProperties, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { calendarDates, shiftDateKey, toLocalDateTime, toUtc } from './calendar';

interface Props {
  value: string;
  onChange: (value: string) => void;
  ariaLabel: string;
  disabled?: boolean;
}

export default function DateTimePicker({ value, onChange, ariaLabel, disabled = false }: Props) {
  const [open, setOpen] = useState(false);
  const [month, setMonth] = useState(new Date());
  const [date, setDate] = useState('');
  const [time, setTime] = useState('00:00');
  const [error, setError] = useState('');
  const [overlayStyle, setOverlayStyle] = useState<CSSProperties>({ top: 12, left: 12 });
  const trigger = useRef<HTMLButtonElement>(null);
  const popover = useRef<HTMLDivElement>(null);
  const dateId = useId();
  const timeId = useId();

  function updateOverlayPosition() {
    const viewportWidth = window.innerWidth;
    const viewportHeight = window.innerHeight;
    if (viewportWidth <= 800) {
      setOverlayStyle({ top: 12, left: 12, width: viewportWidth - 24 });
      return;
    }
    const triggerRect = trigger.current?.getBoundingClientRect();
    if (!triggerRect) return;
    const popoverRect = popover.current?.getBoundingClientRect();
    const width = popoverRect?.width || 592;
    const height = Math.min(popoverRect?.height || 560, viewportHeight - 24);
    const left = Math.max(12, Math.min(triggerRect.left, viewportWidth - width - 12));
    const below = triggerRect.bottom + 8;
    const above = triggerRect.top - height - 8;
    const top = below + height <= viewportHeight - 12 ? below : Math.max(12, above);
    setOverlayStyle({ top, left });
  }

  useLayoutEffect(() => {
    if (open) updateOverlayPosition();
  }, [open]);

  useEffect(() => {
    if (!open) return;
    function closeOnEscape(event: KeyboardEvent) {
      if (event.key === 'Escape') close();
    }
    document.addEventListener('keydown', closeOnEscape);
    document.addEventListener('scroll', updateOverlayPosition, true);
    window.addEventListener('resize', updateOverlayPosition);
    return () => {
      document.removeEventListener('keydown', closeOnEscape);
      document.removeEventListener('scroll', updateOverlayPosition, true);
      window.removeEventListener('resize', updateOverlayPosition);
    };
  }, [open]);

  function openCalendar() {
    const current = toLocalDateTime(value, new Date());
    setDate(current.date);
    setTime(current.time);
    setMonth(new Date(`${current.date}T00:00:00`));
    setError('');
    setOpen(true);
  }

  function close() {
    setOpen(false);
    trigger.current?.focus();
  }

  function selectDate(next: string) {
    setDate(next);
    setError('');
  }

  function shortcut(type: 'today' | 'tomorrow' | 'now') {
    const current = toLocalDateTime(undefined, new Date());
    const nextDate = type === 'tomorrow' ? shiftDateKey(current.date, 1) : current.date;
    setDate(nextDate);
    setMonth(new Date(`${nextDate}T00:00:00`));
    if (type === 'now') setTime(current.time);
    setError('');
  }

  function apply() {
    if (!date || !time) {
      setError('请选择完整的日期和时间。');
      return;
    }
    onChange(toUtc(date, time).toISOString());
    close();
  }

  const current = toLocalDateTime(value, new Date());
  return <div className="date-range">
    <button type="button" ref={trigger} className="date-button" aria-label={ariaLabel} disabled={disabled} onClick={openCalendar}>
      {current.date} {current.time}
    </button>
    {open && createPortal(<>
      <div className="calendar-backdrop single-calendar-backdrop" onClick={close} />
      <div className="calendar-overlay single-calendar-overlay" style={overlayStyle}>
        <div className="calendar-popover" role="dialog" aria-label={`${ariaLabel}选择`} ref={popover}>
          <div className="calendar-left">
            <div className="calendar-top"><strong>{month.getFullYear()} 年 {month.getMonth() + 1} 月</strong><div className="month-nav">
              <button type="button" aria-label="上个月" onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() - 1, 1))}>‹</button>
              <button type="button" aria-label="下个月" onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() + 1, 1))}>›</button>
            </div></div>
            <div className="shortcuts">
              <button type="button" onClick={() => shortcut('today')}>今天</button>
              <button type="button" onClick={() => shortcut('tomorrow')}>明天</button>
              <button type="button" onClick={() => shortcut('now')}>现在</button>
            </div>
            <div className="week">{['一', '二', '三', '四', '五', '六', '日'].map(day => <span key={day}>{day}</span>)}</div>
            <div className="calendar-grid">{calendarDates(month).map((day, index) => day ? <button type="button" key={day} className={`day ${day === date ? 'selected' : ''}`} aria-label={day} onClick={() => selectDate(day)}>{Number(day.slice(-2))}</button> : <span key={`empty-${index}`} className="day outside" />)}</div>
          </div>
          <div className="calendar-right">
            <div className="draft-status">正在设置{ariaLabel}<br /><strong>{date || '选择日期'} {time}</strong></div>
            <div className="date-fields">
              <label className="field-label" htmlFor={dateId}>日期</label>
              <input id={dateId} aria-label="日期" type="date" value={date} onChange={event => { setDate(event.target.value); setError(''); }} />
              <label className="field-label" htmlFor={timeId}>时间</label>
              <input id={timeId} aria-label="时间" type="time" value={time} onChange={event => { setTime(event.target.value); setError(''); }} />
            </div>
            <div className="range-explain">按 Asia/Shanghai 选择，精确到分钟；可选择未来时间。</div>
            <div className="calendar-error" role="alert">{error}</div>
            <div className="calendar-actions"><button type="button" className="button" onClick={close}>取消</button><button type="button" className="button primary" onClick={apply}>应用</button></div>
            <div className="calendar-note">Esc / 点击外部关闭<br />取消不会修改当前生效时间</div>
          </div>
        </div>
      </div>
    </>, document.body)}
  </div>;
}
