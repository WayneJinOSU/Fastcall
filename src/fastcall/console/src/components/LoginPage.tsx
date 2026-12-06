import { FormEvent, useState } from 'react';
import { api, ApiError } from '../api/client';
import { ConsoleSession } from '../api/types';
import BrandMark from './BrandMark';
import { ShellIcon } from './ShellIcon';
import './LoginPage.css';

export default function LoginPage({ onLogin }: { onLogin: (session: ConsoleSession) => void }) {
  const [actorId, setActorId] = useState('');
  const [password, setPassword] = useState('');
  const [passwordVisible, setPasswordVisible] = useState(false);
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError('');
    try {
      const session = await api<ConsoleSession>('/login', {
        method: 'POST',
        body: JSON.stringify({ actor_id: actorId, password }),
      });
      onLogin(session);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '登录服务不可用');
    } finally {
      setSubmitting(false);
    }
  }

  return <main className="login-page">
    <section className="login-visual" aria-label="Fastcall 产品介绍">
      <div className="login-brand"><BrandMark /><div><div className="brand-name">Fastcall</div><div className="brand-subtitle">VOICE AI CONSOLE</div></div></div>
      <div className="login-copy"><div className="login-kicker">AI VOICE, HUMAN TOUCH</div><h1>让每一次对话，<br /><span>自然发生。</span></h1><p>从一个任务，到每一次真实对话。<br />让智能语音运营更清晰、更从容。</p></div>
      <div className="login-signal" aria-hidden="true"><svg viewBox="0 0 900 270" fill="none" preserveAspectRatio="none"><defs><linearGradient id="login-signal-line" x1="0" y1="0" x2="900" y2="0" gradientUnits="userSpaceOnUse"><stop stopColor="#6656cb" stopOpacity="0"/><stop offset=".25" stopColor="#7c69e2"/><stop offset=".55" stopColor="#c0b5ff"/><stop offset=".8" stopColor="#7663df"/><stop offset="1" stopColor="#6656cb" stopOpacity="0"/></linearGradient><linearGradient id="login-signal-area" x1="0" y1="0" x2="0" y2="1"><stop stopColor="#8974ef" stopOpacity=".16"/><stop offset="1" stopColor="#8974ef" stopOpacity="0"/></linearGradient></defs><path className="login-signal-area" d="M0 160C40 160 48 160 80 160S112 158 130 160C150 162 160 170 175 160C195 146 202 92 218 92C236 92 238 210 255 210C274 210 279 40 298 40C316 40 321 232 340 232C359 232 366 72 384 72C404 72 405 190 425 190C445 190 450 113 468 113C487 113 490 172 510 172C532 172 540 145 560 145C583 145 589 160 612 160C644 160 650 158 680 160C728 163 744 153 790 157C830 160 852 160 900 160V270H0Z" fill="url(#login-signal-area)"/><path className="login-signal-line" d="M0 160C40 160 48 160 80 160S112 158 130 160C150 162 160 170 175 160C195 146 202 92 218 92C236 92 238 210 255 210C274 210 279 40 298 40C316 40 321 232 340 232C359 232 366 72 384 72C404 72 405 190 425 190C445 190 450 113 468 113C487 113 490 172 510 172C532 172 540 145 560 145C583 145 589 160 612 160C644 160 650 158 680 160C728 163 744 153 790 157C830 160 852 160 900 160" stroke="url(#login-signal-line)" strokeWidth="2.5"/><circle cx="384" cy="72" r="5" fill="#c2b7ff"/><circle cx="384" cy="72" r="12" stroke="#b7a8ff" strokeOpacity=".25"/></svg></div>
      <div className="login-signal-label"><i></i>Voice intelligence, in perfect sync.</div>
      <div className="login-features"><div><ShellIcon name="tasks" />智能任务编排</div><div><ShellIcon name="calls" />实时通话观测</div><div><ShellIcon name="reports" />多维效果分析</div></div>
    </section>
    <section className="login-panel">
      <form className="login-card" onSubmit={submit}>
        <div className="login-mobile-brand"><BrandMark /><strong>Fastcall</strong></div>
        <div className="login-overline">WELCOME BACK</div><h2>欢迎回来</h2><p className="login-intro">登录以继续管理你的语音工作区</p>
        <div className={`form-error ${error ? 'visible' : ''}`} role={error ? 'alert' : undefined}>{error}</div>
        <label className="login-field" htmlFor="login-actor">账号</label><div className="login-input"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="12" cy="8" r="3.5" stroke="currentColor" strokeWidth="1.6"/><path d="M5 20c.5-4.5 2.8-6.5 7-6.5s6.5 2 7 6.5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"/></svg><input id="login-actor" autoFocus autoComplete="username" placeholder="请输入账号" value={actorId} onChange={event => setActorId(event.target.value)} required /></div>
        <label className="login-field" htmlFor="login-password">密码</label><div className="login-input"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><rect x="5" y="10" width="14" height="10" rx="2.5" stroke="currentColor" strokeWidth="1.6"/><path d="M8 10V7a4 4 0 0 1 8 0v3M12 14v2" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"/></svg><input id="login-password" type={passwordVisible ? 'text' : 'password'} autoComplete="current-password" placeholder="请输入密码" value={password} onChange={event => setPassword(event.target.value)} required /><button type="button" className="password-toggle" aria-label={passwordVisible ? '隐藏密码' : '显示密码'} onClick={() => setPasswordVisible(value => !value)}><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M3 12s3.5-6 9-6 9 6 9 6-3.5 6-9 6-9-6-9-6Z" stroke="currentColor" strokeWidth="1.5"/><circle cx="12" cy="12" r="2.5" stroke="currentColor" strokeWidth="1.5"/>{passwordVisible && <path d="m5 5 14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>}</svg></button></div>
        <button className="button primary login-button" disabled={submitting}><span>{submitting ? '登录中…' : '进入工作台'}</span>{!submitting && <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M5 12h14M14 7l5 5-5 5" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"/></svg>}</button>
        <div className="login-help">遇到登录问题？请联系工作区管理员</div>
      </form>
      <footer className="login-footer"><span>© 2026 FASTCALL</span><span>VOICE AI OPERATIONS</span></footer>
    </section>
  </main>;
}
