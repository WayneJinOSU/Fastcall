import { useEffect, useRef, useState } from 'react';
import { listTasks } from '../tasks/api';
import { OutboundTask } from '../tasks/types';

export interface TaskSelection {
  task_id: string;
  name: string;
}

export default function TaskCombobox({
  value, onChange,
}: {
  value: TaskSelection | null;
  onChange: (value: TaskSelection | null) => void;
}) {
  const [search, setSearch] = useState('');
  const [open, setOpen] = useState(false);
  const [tasks, setTasks] = useState<OutboundTask[]>([]);
  const [loading, setLoading] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setLoading(true);
    listTasks({ search, limit: 50 }, controller.signal)
      .then(result => setTasks(result.items))
      .catch(err => { if (err.name !== 'AbortError') setTasks([]); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [search, open]);

  useEffect(() => {
    if (!open) return;
    function close(event: MouseEvent) {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) setOpen(false);
    }
    function escape(event: KeyboardEvent) {
      if (event.key === 'Escape') setOpen(false);
    }
    document.addEventListener('mousedown', close);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('mousedown', close);
      document.removeEventListener('keydown', escape);
    };
  }, [open]);

  return <div className="task-combobox" ref={rootRef}>
    <label>所属任务<input
      aria-label="所属任务"
      value={value ? value.name : search}
      onFocus={() => setOpen(true)}
      onChange={event => {
        setSearch(event.target.value);
        onChange(null);
        setOpen(true);
      }}
      placeholder="按名称或客户任务 ID 搜索"
    /></label>
    {open && <div className="task-options" role="listbox" aria-label="所属任务">
      {loading ? <div className="empty-state">正在搜索任务…</div> : tasks.length ? tasks.map(task => <button
        type="button" role="option" aria-selected={value?.task_id === task.task_id} key={task.task_id}
        onClick={() => {
          onChange({ task_id: task.task_id, name: task.name });
          setSearch('');
          setOpen(false);
        }}
      ><strong>{task.name}</strong><span>{task.customer_task_id}</span></button>) : <div className="empty-state">暂无匹配任务</div>}
    </div>}
  </div>;
}
