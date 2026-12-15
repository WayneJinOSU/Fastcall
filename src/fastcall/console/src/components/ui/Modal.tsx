import { FormEvent, ReactNode, useEffect, useRef } from 'react';

export default function Modal({
  titleId, title, children, onClose, onSubmit, variant = 'center', closeDisabled = false,
}: {
  titleId: string;
  title: string;
  children: ReactNode;
  onClose: () => void;
  onSubmit?: (event: FormEvent) => void;
  variant?: 'center' | 'drawer';
  closeDisabled?: boolean;
}) {
  const containerRef = useRef<HTMLElement | null>(null);
  const closeRef = useRef(onClose);
  const closeDisabledRef = useRef(closeDisabled);
  closeRef.current = onClose;
  closeDisabledRef.current = closeDisabled;

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const focusable = containerRef.current?.querySelectorAll<HTMLElement>(
      'button, input, select, textarea, [tabindex]:not([tabindex="-1"])',
    );
    const firstInput = containerRef.current?.querySelector<HTMLElement>('input, select, textarea');
    (firstInput || focusable?.[0])?.focus();

    function onKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        event.preventDefault();
        if (!closeDisabledRef.current) closeRef.current();
        return;
      }
      if (event.key !== 'Tab' || !focusable?.length) return;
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
      document.removeEventListener('keydown', onKeyDown);
      previous?.focus();
    };
  }, []);

  const content = <>
    <div className="modal-head"><h2 id={titleId}>{title}</h2><button type="button" className="icon-close" aria-label="关闭" onClick={onClose} disabled={closeDisabled}>×</button></div>
    {children}
  </>;
  return <div className={`modal-overlay${variant === 'drawer' ? ' drawer-overlay' : ''}`} role="presentation" onMouseDown={event => {
    if (event.target === event.currentTarget && !closeDisabled) onClose();
  }}>
    {onSubmit ? <form ref={node => { containerRef.current = node; }} className={`modal${variant === 'drawer' ? ' drawer' : ''}`} role="dialog" aria-modal="true" aria-labelledby={titleId} onSubmit={onSubmit}>{content}</form>
      : <div ref={node => { containerRef.current = node; }} className={`modal${variant === 'drawer' ? ' drawer' : ''}`} role="dialog" aria-modal="true" aria-labelledby={titleId}>{content}</div>}
  </div>;
}
