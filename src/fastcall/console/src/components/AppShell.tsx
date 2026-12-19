import { ReactNode, useEffect, useMemo, useRef, useState } from 'react';
import { Link, NavLink, useLocation } from 'react-router-dom';
import { TenantSummary } from '../api/types';
import BrandMark from './BrandMark';
import CommandPalette, { CommandItem } from './CommandPalette';
import { ShellIcon, ShellIconName } from './ShellIcon';
import Select from './ui/Select';
import './AppShell.css';

interface NavigationItem {
  label: string;
  to: string;
  icon: ShellIconName;
  description: string;
  end?: boolean;
}

function navigationGroups(role?: string, activeTenantId?: string): { label: string; items: NavigationItem[] }[] {
  const groups: { label: string; items: NavigationItem[] }[] = [
    { label: '外呼运营', items: [
      { label: '外呼任务', to: '/tasks', icon: 'tasks', description: '编排与监控外呼任务' },
      { label: '通话记录', to: '/calls', icon: 'calls', description: '查询通话状态与详情' },
    ] },
    { label: '技术观测', items: [
      { label: '通话技术分析', to: '/reports/agent', icon: 'reports', description: '洞察语音质量与运行指标' },
    ] },
    { label: '机器人配置', items: [
      { label: 'Robot 应用', to: '/apps', icon: 'apps', description: '管理语音机器人与发布配置' },
    ] },
    { label: '账务中心', items: [
      { label: '费用账单', to: '/billing', icon: 'reports', description: '查看通信分钟与客户费用' },
    ] },
  ];
  if (role === 'owner' || role === 'admin') groups.push({ label: 'Tenant 管理', items: [
    { label: 'Tenant 设置', to: `/tenants/${activeTenantId}`, icon: 'tenant', description: '管理当前团队与成员' },
    { label: '回调设置', to: '/callbacks', icon: 'callbacks', description: '配置事件回调与投递' },
  ] });
  if (role === 'owner') groups.push({ label: '组织管理', items: [
    { label: 'Tenant', to: '/tenants', icon: 'tenant', description: '查看和管理全部 Tenant', end: true },
    { label: '全局账号', to: '/users', icon: 'users', description: '管理跨组织账号' },
    { label: 'SIP 线路', to: '/trunks', icon: 'trunks', description: '管理线路与供应商连接' },
  ] });
  return groups;
}

function breadcrumb(pathname: string): { label: string; to?: string }[] {
  if (pathname === '/tenants') return [{ label: '组织管理' }, { label: 'Tenant' }];
  if (pathname.startsWith('/tenants/')) return [{ label: 'Tenant 管理' }, { label: 'Tenant 设置' }];
  if (pathname === '/users') return [{ label: '组织管理' }, { label: '全局账号' }];
  if (pathname === '/trunks') return [{ label: '组织管理' }, { label: 'SIP 线路' }];
  if (pathname === '/callbacks') return [{ label: 'Tenant 管理' }, { label: '回调设置' }];
  if (pathname === '/billing') return [{ label: '账务中心' }, { label: '费用账单' }];
  if (pathname.startsWith('/reports/agent')) return [{ label: '技术观测' }, { label: '通话技术分析' }];
  if (pathname.startsWith('/apps/')) return [{ label: 'Robot 应用', to: '/apps' }, { label: '编辑配置' }];
  if (pathname === '/apps') return [{ label: '机器人配置' }, { label: 'Robot 应用' }];
  if (pathname === '/calls') return [{ label: '外呼运营' }, { label: '通话记录' }];
  if (pathname.startsWith('/calls/')) return [{ label: '通话记录', to: '/calls' }, { label: 'Call 详情' }];
  if (pathname.startsWith('/tasks/')) return [{ label: '外呼任务', to: '/tasks' }, { label: '任务详情' }];
  return [{ label: '外呼运营' }, { label: '外呼任务', to: '/tasks' }];
}

const roleLabels: Record<string, string> = { owner: '超级管理员', admin: '租户管理员', operator: '操作员', viewer: '只读成员' };

export default function AppShell({
  children, actorId, onLogout, role, tenants = [], activeTenantId, onSwitch,
}: {
  children: ReactNode;
  actorId: string;
  onLogout: () => void;
  role?: string;
  tenants?: TenantSummary[];
  activeTenantId?: string;
  onSwitch?: (tenantId: string) => void;
}) {
  const location = useLocation();
  const [commandOpen, setCommandOpen] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const sidebarRef = useRef<HTMLElement>(null);
  const menuButtonRef = useRef<HTMLButtonElement>(null);
  const mainRef = useRef<HTMLElement>(null);
  const crumbs = breadcrumb(location.pathname);
  const groups = useMemo(() => navigationGroups(role, activeTenantId), [role, activeTenantId]);
  const activeTenant = tenants.find(tenant => tenant.tenant_id === activeTenantId);
  const commandItems = useMemo<CommandItem[]>(() => [
    { label: '新建外呼任务', description: '创建一次新的智能外呼', to: '/tasks/new', icon: 'create', section: '快捷操作', keywords: '创建 campaign' },
    ...groups.flatMap(group => group.items.map(item => ({ ...item, section: '页面导航', keywords: group.label }))),
  ], [groups]);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        setMobileOpen(false);
        setCommandOpen(value => !value);
      }
    }
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, []);

  useEffect(() => setMobileOpen(false), [location.pathname]);

  useEffect(() => {
    if (!mobileOpen) return;
    const previousOverflow = document.body.style.overflow;
    const mainElement = mainRef.current;
    const sidebarElement = sidebarRef.current;
    document.body.style.overflow = 'hidden';
    if (mainElement) {
      mainElement.inert = true;
      mainElement.setAttribute('aria-hidden', 'true');
    }
    sidebarElement?.querySelector<HTMLElement>('.sidebar-close')?.focus();
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        event.preventDefault();
        setMobileOpen(false);
        return;
      }
      if (event.key !== 'Tab') return;
      const focusable = sidebarElement?.querySelectorAll<HTMLElement>('a[href], button:not(:disabled), input, select, textarea, [tabindex]:not([tabindex="-1"])');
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
      if (mainElement) {
        mainElement.inert = false;
        mainElement.removeAttribute('aria-hidden');
      }
      document.removeEventListener('keydown', onKeyDown);
      menuButtonRef.current?.focus();
    };
  }, [mobileOpen]);

  const navClass = ({ isActive }: { isActive: boolean }) => `nav-item ${isActive ? 'active' : ''}`;
  return <div className="shell">
    {mobileOpen && <button className="sidebar-backdrop" aria-label="关闭导航" onClick={() => setMobileOpen(false)} />}
    <aside ref={sidebarRef} className={`sidebar ${mobileOpen ? 'mobile-open' : ''}`} role={mobileOpen ? 'dialog' : undefined} aria-modal={mobileOpen ? true : undefined} aria-label="主导航">
      <Link to="/tasks" className="brand"><BrandMark /><span><span className="brand-name">Fastcall</span><span className="brand-subtitle">Voice AI Console</span></span></Link>
      <button className="sidebar-close" aria-label="收起导航" onClick={() => setMobileOpen(false)}><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"/></svg></button>
      <div className="sidebar-workspace"><span className="workspace-monogram">{activeTenant?.name.slice(0, 2).toUpperCase() || 'FC'}</span><div><strong>{activeTenant?.name || 'Fastcall Workspace'}</strong><span>{role ? roleLabels[role] || '工作区' : '语音工作区'}</span></div></div>
      <nav className="nav">
        {groups.map(group => <div className="nav-section" key={group.label}>
          <div className="nav-label">{group.label}</div>
          {group.items.map(item => <NavLink className={navClass} to={item.to} end={item.end} key={item.to}><ShellIcon name={item.icon} /><span>{item.label}</span><span className="nav-active-mark" /></NavLink>)}
        </div>)}
      </nav>
      <div className="sidebar-signal">
        <div className="signal-wave" aria-hidden="true">{[10, 18, 28, 15, 34, 22, 12, 25, 16, 8].map((height, index) => <i key={index} style={{ height }} />)}</div>
        <strong>Voice intelligence</strong>
        <span>让每一次对话自然发生</span>
      </div>
      <div className="sidebar-foot"><span className="avatar">{actorId.slice(0, 1).toUpperCase()}</span><div><div className="workspace-name" title={actorId}>{actorId}</div><div className="workspace-role">{role ? roleLabels[role] || 'Fastcall Workspace' : 'Fastcall Workspace'}</div></div><button className="logout-button" aria-label="退出登录" title="退出登录" onClick={onLogout}><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M15 4h4a1.5 1.5 0 0 1 1.5 1.5v13A1.5 1.5 0 0 1 19 20h-4M10 8l-4 4 4 4M6 12h11" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></svg></button></div>
    </aside>
    <main className="main" ref={mainRef}>
      <header className="topbar">
        <button className="menu-button" ref={menuButtonRef} aria-label="打开导航" aria-expanded={mobileOpen} onClick={() => setMobileOpen(true)}><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"/></svg></button>
        <div className="topbar-breadcrumbs">{crumbs.map((crumb, index) => <span key={crumb.label} className="breadcrumb-item">{index > 0 && <span className="separator">/</span>}{index === crumbs.length - 1 ? <strong>{crumb.label}</strong> : crumb.to ? <Link className="breadcrumb-link" to={crumb.to}>{crumb.label}</Link> : crumb.label}</span>)}</div>
        <div className="topbar-right">
          <button className="command-trigger" onClick={event => { event.currentTarget.focus(); setCommandOpen(true); }} aria-label="快速导航，Command K"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="11" cy="11" r="6.5" stroke="currentColor" strokeWidth="1.7"/><path d="m16 16 4 4" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round"/></svg><span>快速跳转</span><kbd>⌘ K</kbd></button>
          {role === 'owner' && tenants.length > 0 && <div className="tenant-switch"><span className="tenant-context-label">当前 Tenant</span><Select ariaLabel="当前团队" value={activeTenantId || ''} onChange={value => onSwitch?.(value)} options={tenants.map(tenant => ({ value: tenant.tenant_id, label: tenant.name }))} /></div>}
          {role !== 'owner' && tenants.length > 0 && <div className="tenant-current"><span className="tenant-context-label">当前 Tenant</span><strong>{activeTenant?.name}</strong></div>}
        </div>
      </header>
      {children}
    </main>
    {commandOpen && <CommandPalette items={commandItems} onClose={() => setCommandOpen(false)} />}
  </div>;
}
