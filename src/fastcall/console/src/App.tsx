import { useEffect, useState } from 'react';
import { Navigate, Route, Routes, useLocation, useNavigate, useParams } from 'react-router-dom';
import { api, setCsrfToken } from './api/client';
import { ConsoleSession, TenantSummary } from './api/types';
import AppShell from './components/AppShell';
import LoginPage from './components/LoginPage';
import AppListPage from './features/apps/AppListPage';
import AppEditorPage from './features/editor/AppEditorPage';
import TaskListPage from './features/tasks/TaskListPage';
import TaskCreatePage from './features/tasks/TaskCreatePage';
import UsersPage from './features/users/UsersPage';
import TaskDetailPage from './features/tasks/TaskDetailPage';
import CallDetailPage from './features/calls/CallDetailPage';
import CallListPage from './features/calls/CallListPage';
import CallbacksPage from './features/callbacks/CallbacksPage';
import AgentReportsPage from './features/agent-reports/AgentReportsPage';
import BillingPage from './features/billing/BillingPage';
import TeamPage from './features/team/TeamPage';
import TenantListPage from './features/team/TenantListPage';
import TrunksPage from './features/team/TrunksPage';

function TenantDetailRoute({ session, tenants, onSwitch }: {
  session: ConsoleSession;
  tenants: TenantSummary[];
  onSwitch: (tenantId: string, destination?: string) => void;
}) {
  const { tenantId = '' } = useParams();
  const tenant = tenants.find(item => item.tenant_id === tenantId);
  const canManage = session.role === 'owner' || session.role === 'admin';
  const mustSwitch = canManage && session.role === 'owner' && tenant?.status === 'active' && session.tenant_id !== tenantId;
  if (!canManage) return <Navigate to="/tasks" replace />;
  if (session.role !== 'owner' && session.tenant_id !== tenantId) {
    return <Navigate to={`/tenants/${session.tenant_id}`} replace />;
  }
  if (tenants.length === 0) return <div className="page-loading">正在加载 Tenant…</div>;
  if (!tenant || tenant.status !== 'active') return <Navigate to="/tenants" replace />;
  if (mustSwitch) return <div className="page"><section className="panel"><h1>切换到 {tenant.name}</h1><p className="description">当前账号尚未切换到此 Tenant。</p><button className="button primary" onClick={() => onSwitch(tenantId, `/tenants/${tenantId}`)}>切换并查看</button></section></div>;
  return <TeamPage role={session.role} tenant={tenant} />;
}

export default function App() {
  const navigate = useNavigate();
  const location = useLocation();
  const [session, setSession] = useState<ConsoleSession | null>(null);
  const [tenants, setTenants] = useState<TenantSummary[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    api<ConsoleSession>('/session')
      .then(value => {
        setCsrfToken(value.csrf_token);
        setSession(value);
      })
      .catch(() => setSession(null))
      .finally(() => setLoading(false));
    const unauthorized = () => {
      setCsrfToken('');
      setSession(null);
    };
    window.addEventListener('console:unauthorized', unauthorized);
    return () => window.removeEventListener('console:unauthorized', unauthorized);
  }, []);

  useEffect(() => {
    if (!session) {
      setTenants([]);
      return;
    }
    api<{ items: TenantSummary[] }>('/tenants')
      .then(value => setTenants(value.items))
      .catch(() => setTenants([]));
  }, [session]);

  async function switchTenant(tenantId: string, destination?: string) {
    const value = await api<ConsoleSession>('/tenant-switch', {
      method: 'POST', body: JSON.stringify({ tenant_id: tenantId }),
    });
    setCsrfToken(value.csrf_token);
    const currentDestination = location.pathname.startsWith('/tenants/')
      ? `/tenants/${tenantId}`
      : `${location.pathname}${location.search}`;
    navigate(destination ?? currentDestination);
    setSession(value);
  }

  function login(value: ConsoleSession) {
    setCsrfToken(value.csrf_token);
    setSession(value);
  }

  async function logout() {
    try {
      await api('/logout', { method: 'POST' });
    } finally {
      setCsrfToken('');
      setSession(null);
    }
  }

  if (loading) return <div className="page-loading">正在加载控制台…</div>;
  if (!session) return <LoginPage onLogin={login} />;

  return <AppShell
    actorId={session.actor_id}
    role={session.role}
    tenants={tenants.filter(tenant => tenant.status === 'active')}
    activeTenantId={session.tenant_id}
    onSwitch={tenantId => void switchTenant(tenantId)}
    onLogout={() => void logout()}
  ><Routes key={session.tenant_id}>
    <Route path="/tasks" element={<TaskListPage />} />
    <Route path="/tasks/new" element={<TaskCreatePage />} />
    <Route path="/users" element={session.role === 'owner' ? <UsersPage /> : <Navigate to="/tasks" replace />} />
    <Route path="/tenants" element={session.role === 'owner' ? <TenantListPage onEnter={tenantId => void switchTenant(tenantId, `/tenants/${tenantId}`)} /> : <Navigate to="/tasks" replace />} />
    <Route path="/tenants/:tenantId" element={<TenantDetailRoute session={session} tenants={tenants} onSwitch={(tenantId, destination) => void switchTenant(tenantId, destination)} />} />
    <Route path="/trunks" element={session.role === 'owner' ? <TrunksPage /> : <Navigate to="/tasks" replace />} />
    <Route path="/team" element={<Navigate to={`/tenants/${session.tenant_id}`} replace />} />
    <Route path="/tasks/:taskId" element={<TaskDetailPage />} />
    <Route path="/calls" element={<CallListPage role={session.role} />} />
    <Route path="/calls/:callId" element={<CallDetailPage role={session.role} />} />
    <Route path="/callbacks" element={<CallbacksPage role={session.role} />} />
    <Route path="/billing" element={<BillingPage role={session.role} />} />
    <Route path="/reports/agent" element={<AgentReportsPage role={session.role} />} />
    <Route path="/apps" element={<AppListPage />} />
    <Route path="/apps/:appId/edit" element={<AppEditorPage />} />
    <Route path="*" element={<Navigate to="/tasks" replace />} />
  </Routes></AppShell>;
}
