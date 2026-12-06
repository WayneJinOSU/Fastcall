import { KeyboardEvent, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ShellIcon, ShellIconName } from './ShellIcon';

export interface CommandItem {
  label: string;
  description: string;
  to: string;
  icon: ShellIconName;
  section: string;
  keywords?: string;
}

export default function CommandPalette({ items, onClose }: { items: CommandItem[]; onClose: () => void }) {
  const navigate = useNavigate();
  const listboxId = useId();
  const [query, setQuery] = useState('');
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  const filtered = useMemo(() => {
    const value = query.trim().toLowerCase();
    if (!value) return items;
    return items.filter(item => `${item.label} ${item.description} ${item.section} ${item.keywords || ''}`.toLowerCase().includes(value));
  }, [items, query]);

  const activeOptionId = filtered[activeIndex] ? `${listboxId}-option-${activeIndex}` : undefined;

  useEffect(() => {
    if (!activeOptionId) return;
    document.getElementById(activeOptionId)?.scrollIntoView?.({ block: 'nearest' });
  }, [activeOptionId]);

  useEffect(() => setActiveIndex(0), [query]);

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    inputRef.current?.focus();
    function onKeyDown(event: globalThis.KeyboardEvent) {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeRef.current();
        return;
      }
      if (event.key !== 'Tab') return;
      const focusable = dialogRef.current?.querySelectorAll<HTMLElement>('input, button:not(:disabled)');
      if (!focusable?.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.body.style.overflow = previousOverflow;
      document.removeEventListener('keydown', onKeyDown);
      previous?.focus();
    };
  }, []);

  function run(item: CommandItem) {
    navigate(item.to);
    onClose();
  }

  function onSearchKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (!filtered.length) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setActiveIndex(index => (index + 1) % filtered.length);
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setActiveIndex(index => (index - 1 + filtered.length) % filtered.length);
    } else if (event.key === 'Enter') {
      event.preventDefault();
      run(filtered[activeIndex]);
    }
  }

  let previousSection = '';
  return <div className="command-overlay" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) onClose(); }}>
    <div className="command-dialog" role="dialog" aria-modal="true" aria-labelledby="command-title" ref={dialogRef}>
      <h2 id="command-title" className="sr-only">快速导航</h2>
      <div className="command-search">
        <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="11" cy="11" r="6.5" stroke="currentColor" strokeWidth="1.8"/><path d="m16 16 4 4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"/></svg>
        <input ref={inputRef} role="combobox" aria-autocomplete="list" aria-expanded="true" aria-controls={listboxId} aria-activedescendant={activeOptionId} aria-label="搜索页面或操作" placeholder="搜索页面或操作…" value={query} onChange={event => setQuery(event.target.value)} onKeyDown={onSearchKeyDown} />
        <kbd>ESC</kbd>
      </div>
      <div className="command-results" id={listboxId} role="listbox" aria-label="导航结果">
        {filtered.length === 0 ? <div className="command-empty"><span>没有匹配的结果</span><small>试试“任务”“通话”或“Robot”</small></div> : filtered.map((item, index) => {
          const showSection = item.section !== previousSection;
          previousSection = item.section;
          return <div key={`${item.to}-${item.label}`} role="presentation">
            {showSection && <div className="command-section">{item.section}</div>}
            <button id={`${listboxId}-option-${index}`} className={`command-item ${index === activeIndex ? 'active' : ''}`} role="option" aria-selected={index === activeIndex} onMouseEnter={() => setActiveIndex(index)} onClick={() => run(item)}>
              <span className="command-item-icon"><ShellIcon name={item.icon} /></span>
              <span className="command-item-copy"><strong>{item.label}</strong><small>{item.description}</small></span>
              <svg className="command-enter" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="m9 5 7 7-7 7" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"/></svg>
            </button>
          </div>;
        })}
      </div>
      <div className="command-footer"><span><kbd>↑</kbd><kbd>↓</kbd> 选择</span><span><kbd>↵</kbd> 打开</span><span className="command-footer-brand">FASTCALL COMMAND</span></div>
    </div>
  </div>;
}
