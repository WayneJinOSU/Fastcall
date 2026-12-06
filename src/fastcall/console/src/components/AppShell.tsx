import { ReactNode } from 'react';
import { Link, NavLink, useLocation } from 'react-router-dom';
import { TenantSummary } from '../api/types';
import Select from './ui/Select';
import './AppShell.css';

function Icon({ name }: { name: 'tasks' | 'reports' | 'apps' }) {
  if (name === 'tasks') return <svg viewBox="0 0 24 24" fill="none"><rect x="5" y="3.5" width="14" height="17" rx="2" stroke="currentColor" strokeWidth="1.7"/><path d="M9 8h6M9 12h6M9 16h4" stroke="currentColor" strokeWidth="1.7"/></svg>;
  if (name === 'reports') return <svg viewBox="0 0 24 24" fill="none"><path d="M4 19V5M4 19h16M7 15l4-4 3 2 5-6" stroke="currentColor" strokeWidth="1.7"/></svg>;
  return <svg viewBox="0 0 24 24" fill="none"><rect x="4" y="4" width="6" height="6" rx="1.5" stroke="currentColor" strokeWidth="1.7"/><rect x="14" y="4" width="6" height="6" rx="1.5" stroke="currentColor" strokeWidth="1.7"/><rect x="4" y="14" width="6" height="6" rx="1.5" stroke="currentColor" strokeWidth="1.7"/><rect x="14" y="14" width="6" height="6" rx="1.5" stroke="currentColor" strokeWidth="1.7"/></svg>;
}

function breadcrumb(pathname: string): { label: string; to?: string }[] {
  if (pathname === '/tenants') return [{ label: '组织管理' }, { label: 'Tenant' }];
  if (pathname.startsWith('/tenants/')) return [{ label: 'Tenant 管理' }, { label: 'Tenant 设置' }];
  if (pathname === '/users') return [{ label: '组织管理' }, { label: '全局账号' }];
  if (pathname === '/trunks') return [{ label: '组织管理' }, { label: 'SIP 线路' }];
  if (pathname === '/callbacks') return [{ label: 'Tenant 管理' }, { label: '回调设置' }];
  if (pathname.startsWith('/reports/agent')) return [{ label: '技术观测' }, { label: '通话技术分析' }];
  if (pathname.startsWith('/apps/')) return [{ label: 'Robot 应用', to: '/apps' }, { label: '编辑配置' }];
  if (pathname === '/apps') return [{ label: '机器人配置' }, { label: 'Robot 应用' }];
  if (pathname === '/calls') return [{ label: '外呼运营' }, { label: '通话记录' }];
  if (pathname.startsWith('/calls/')) return [{ label: '通话记录', to: '/calls' }, { label: 'Call 详情' }];
  if (pathname.startsWith('/tasks/')) return [{ label: '外呼任务', to: '/tasks' }, { label: '任务详情' }];
  return [{ label: '外呼运营' }, { label: '外呼任务', to: '/tasks' }];
}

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
  const crumbs = breadcrumb(location.pathname);
  const navClass = ({ isActive }: { isActive: boolean }) => `nav-item ${isActive ? 'active' : ''}`;
  return <div className="shell">
    <aside className="sidebar" aria-label="主导航">
      <Link to="/tasks" className="brand"><span className="brand-mark">F</span><span><span className="brand-name">Fastcall</span><span className="brand-subtitle">Console</span></span></Link>
      <nav className="nav">
        <div className="nav-section"><div className="nav-label">外呼运营</div><NavLink className={navClass} to="/tasks"><Icon name="tasks" />外呼任务</NavLink><NavLink className={navClass} to="/calls"><Icon name="reports" />通话记录</NavLink></div>
        <div className="nav-section"><div className="nav-label">技术观测</div><NavLink className={navClass} to="/reports/agent"><Icon name="reports" />通话技术分析</NavLink></div>
        <div className="nav-section"><div className="nav-label">机器人配置</div><NavLink className={navClass} to="/apps"><Icon name="apps" />Robot 应用</NavLink></div>
        {(role === 'owner' || role === 'admin') && <div className="nav-section"><div className="nav-label">Tenant 管理</div><NavLink className={navClass} to={`/tenants/${activeTenantId}`}><Icon name="apps" />Tenant 设置</NavLink><NavLink className={navClass} to="/callbacks"><Icon name="reports" />回调设置</NavLink></div>}
        {role === 'owner' && <div className="nav-section"><div className="nav-label">组织管理</div><NavLink className={navClass} to="/tenants" end><Icon name="apps" />Tenant</NavLink><NavLink className={navClass} to="/users"><Icon name="apps" />全局账号</NavLink><NavLink className={navClass} to="/trunks"><Icon name="apps" />SIP 线路</NavLink></div>}
      </nav>
      <div className="sidebar-foot"><span className="avatar">{actorId.slice(0, 1).toUpperCase()}</span><div><div className="workspace-name">{actorId}</div><div className="workspace-role">Fastcall Workspace</div></div><button className="logout-button" aria-label="退出登录" title="退出登录" onClick={onLogout}><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M15 4h4a1.5 1.5 0 0 1 1.5 1.5v13A1.5 1.5 0 0 1 19 20h-4M10 8l-4 4 4 4M6 12h11" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></svg></button></div>
    </aside>
    <main className="main">
      <header className="topbar">{crumbs.map((crumb, index) => <span key={crumb.label} className="breadcrumb-item">{index > 0 && <span className="separator">/</span>}{index === crumbs.length - 1 ? <strong>{crumb.label}</strong> : crumb.to ? <Link className="breadcrumb-link" to={crumb.to}>{crumb.label}</Link> : crumb.label}</span>)}<span className="topbar-right">
        {role === 'owner' && tenants.length > 0 && <div className="tenant-switch"><span className="tenant-context-label">当前 Tenant</span><Select ariaLabel="当前团队" value={activeTenantId || ''} onChange={value => onSwitch?.(value)} options={tenants.map(tenant => ({ value: tenant.tenant_id, label: tenant.name }))} /></div>}
        {role !== 'owner' && tenants.length > 0 && <div className="tenant-current"><span className="tenant-context-label">当前 Tenant</span><strong>{tenants.find(tenant => tenant.tenant_id === activeTenantId)?.name}</strong></div>}
      </span></header>
      {children}
    </main>
  </div>;
}
