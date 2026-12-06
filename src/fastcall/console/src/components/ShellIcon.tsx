import { ReactNode } from 'react';

export type ShellIconName = 'tasks' | 'calls' | 'reports' | 'apps' | 'tenant' | 'callbacks' | 'users' | 'trunks' | 'create';

export function ShellIcon({ name }: { name: ShellIconName }) {
  const paths: Record<ShellIconName, ReactNode> = {
    tasks: <><rect x="5" y="3.5" width="14" height="17" rx="2.5" stroke="currentColor" strokeWidth="1.7"/><path d="M9 8h6M9 12h6M9 16h4" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round"/></>,
    calls: <path d="M7.2 4.2 9.7 8 7.9 9.8c1.1 2.4 3 4.3 5.4 5.4l1.8-1.8 3.8 2.5-.7 3c-.2.8-.9 1.3-1.7 1.2C9.7 19.4 4 13.7 3.3 6.9c-.1-.8.4-1.5 1.2-1.7l2.7-1Z" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"/>,
    reports: <><path d="M4 19V5M4 19h16" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round"/><path d="m7 15 4-4 3 2 5-6" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"/></>,
    apps: <><rect x="4" y="4" width="6" height="6" rx="1.7" stroke="currentColor" strokeWidth="1.7"/><rect x="14" y="4" width="6" height="6" rx="1.7" stroke="currentColor" strokeWidth="1.7"/><rect x="4" y="14" width="6" height="6" rx="1.7" stroke="currentColor" strokeWidth="1.7"/><rect x="14" y="14" width="6" height="6" rx="1.7" stroke="currentColor" strokeWidth="1.7"/></>,
    tenant: <path d="M4 20V7l8-3 8 3v13M8 9h2M14 9h2M8 13h2M14 13h2M9 20v-3h6v3M2 20h20" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"/>,
    callbacks: <><path d="M8 7H5a2 2 0 0 0-2 2v3M16 17h3a2 2 0 0 0 2-2v-3" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round"/><path d="m6 4 2 3-2 3M18 20l-2-3 2-3M9 12h6" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"/></>,
    users: <><circle cx="9" cy="8" r="3" stroke="currentColor" strokeWidth="1.7"/><path d="M3.5 19c.3-3.4 2.1-5 5.5-5s5.2 1.6 5.5 5M15 5.4a3 3 0 0 1 0 5.2M17 14.3c2.1.5 3.3 2 3.5 4.7" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round"/></>,
    trunks: <path d="M12 3v18M5 7l7-4 7 4-7 4-7-4ZM5 17l7-4 7 4-7 4-7-4Z" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"/>,
    create: <path d="M12 5v14M5 12h14" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"/>,
  };
  return <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">{paths[name]}</svg>;
}
