import { ChangeEvent, FormEvent, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { ApiError } from '../../api/client';
import { RobotApp } from '../../api/types';
import Select from '../../components/ui/Select';
import { getAppVersion, listApps } from '../apps/api';
import { createTaskWithImport, ImportPreview, previewImport } from './api';

const TIMEZONES = ['Asia/Shanghai', 'UTC', 'America/Mexico_City', 'Asia/Manila'];

export default function TaskCreatePage() {
  const navigate = useNavigate();
  const [apps, setApps] = useState<RobotApp[]>([]);
  const [name, setName] = useState('');
  const [robotAppId, setRobotAppId] = useState('');
  const [timezone, setTimezone] = useState('Asia/Shanghai');
  const [countryCode, setCountryCode] = useState('86');
  const [startMode, setStartMode] = useState('now');
  const [startAt, setStartAt] = useState('');
  const [endAt, setEndAt] = useState('');
  const [maxConcurrent, setMaxConcurrent] = useState('10');
  const [callsPerMinute, setCallsPerMinute] = useState('30');
  const [variables, setVariables] = useState<{ key: string; type?: string }[]>([]);
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const fileInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    listApps().then(response => {
      setApps(response.items.filter(app => app.enabled && app.current_release));
    }).catch(err => setError(err instanceof Error ? err.message : '机器人列表加载失败'));
  }, []);

  const selectedApp = useMemo(() => apps.find(app => app.app_id === robotAppId), [apps, robotAppId]);

  useEffect(() => {
    setVariables([]);
    if (!robotAppId) return;
    let cancelled = false;
    const versionId = apps.find(app => app.app_id === robotAppId)?.current_release?.robot_app_version_id;
    if (!versionId) return;
    getAppVersion(robotAppId, versionId).then(version => {
      if (!cancelled) setVariables(version.app_config?.variables || []);
    }).catch(() => { if (!cancelled) setVariables([]); });
    return () => { cancelled = true; };
  }, [robotAppId]);

  async function onFileChange(event: ChangeEvent<HTMLInputElement>) {
    const selected = event.target.files?.[0] || null;
    setFile(selected);
    setPreview(null);
    setError('');
    if (!selected) return;
    if (!selectedApp) {
      setError('请先选择机器人，再上传工单文件');
      return;
    }
    setPreviewing(true);
    try {
      setPreview(await previewImport(selectedApp.app_code, countryCode, selected));
    } catch (err) {
      setError(err instanceof Error ? err.message : '文件预检失败');
    } finally {
      setPreviewing(false);
    }
  }

  function downloadTemplate() {
    if (!selectedApp) {
      setError('请先选择机器人，模板会按它的变量定义生成');
      return;
    }
    const headers = ['phone', 'customer_contact_id', ...variables.map(variable => variable.key)];
    const sample = ['+8613800138000', 'GD001', ...variables.map(variable => variable.type === 'decimal' ? '1000.00' : variable.type === 'integer' ? '1' : variable.type === 'boolean' ? 'true' : variable.type === 'datetime' ? '2026-01-01T10:00:00' : '示例')];
    const blob = new Blob(['﻿' + headers.join(',') + '\n' + sample.join(',') + '\n'], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `contacts-template-${selectedApp?.app_code || 'robot'}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError('');
    if (!file) {
      setError('请先上传工单文件');
      return;
    }
    if (preview && preview.valid_count === 0) {
      setError('文件中没有可导入的联系人，请修正后重新上传');
      return;
    }
    if (startMode === 'schedule' && startAt && endAt && new Date(startAt) >= new Date(endAt)) {
      setError('发起时间必须早于结束时间');
      return;
    }
    setSubmitting(true);
    try {
      const task = await createTaskWithImport({
        name,
        robot_code: selectedApp?.app_code || '',
        timezone,
        default_country_code: countryCode,
        scheduled_start_at: startMode === 'schedule' ? startAt : '',
        scheduled_end_at: endAt,
        max_concurrent_calls: maxConcurrent,
        calls_per_minute: callsPerMinute,
      }, file);
      navigate(`/tasks/${task.task_id}`);
    } catch (err) {
      if (err instanceof ApiError && err.code === 'IMPORT_VALIDATION_FAILED') {
        const details = err.details as ImportPreview;
        setPreview(details);
        setError('导入校验失败，请按行号修正后重新上传');
      } else {
        setError(err instanceof Error ? err.message : '创建任务失败');
      }
    } finally {
      setSubmitting(false);
    }
  }

  return <div className="page">
    <section className="heading"><div><h1>新建外呼任务</h1><p className="description">导入工单、选择机器人并设定起止时间，创建后可在详情页启动。</p></div><div className="heading-actions"><Link className="button" to="/tasks">返回任务列表</Link></div></section>
    {error && <div className="alert error" role="alert">{error}<button onClick={() => setError('')}>×</button></div>}
    <form onSubmit={submit}>
      <section className="editor-card form-card">
        <div className="editor-card-head"><span className="editor-card-title">基本信息</span></div>
        <div className="form-grid two">
          <label>任务名称<input aria-label="任务名称" value={name} onChange={event => setName(event.target.value)} placeholder="例如：11 月逾期提醒" required /></label>
          <label>机器人<Select ariaLabel="机器人" placeholder="请选择已发布且启用的机器人" value={robotAppId} onChange={setRobotAppId} options={apps.map(app => ({ value: app.app_id, label: app.name }))} /></label>
          <label>时区<Select ariaLabel="时区" value={timezone} onChange={setTimezone} options={TIMEZONES.map(zone => ({ value: zone, label: zone }))} /></label>
          <label>默认国家码<input aria-label="默认国家码" value={countryCode} onChange={event => setCountryCode(event.target.value)} required /></label>
        </div>
      </section>
      <section className="editor-card form-card">
        <div className="editor-card-head"><div><span className="editor-card-title">任务时间</span><span className="editor-card-subtitle">结束后停止新拨号，在途通话可说完；结束 10 分钟后强制收工</span></div></div>
        <div className="form-grid two">
          <label>发起方式<Select ariaLabel="发起方式" value={startMode} onChange={setStartMode} options={[{ value: 'now', label: '立即发起' }, { value: 'schedule', label: '预约时间' }]} /></label>
          {startMode === 'schedule' && <label>发起时间<input aria-label="发起时间" type="datetime-local" value={startAt} onChange={event => setStartAt(event.target.value)} required /></label>}
          <label>结束时间（选填）<input aria-label="结束时间" type="datetime-local" value={endAt} onChange={event => setEndAt(event.target.value)} /></label>
        </div>
      </section>
      <section className="editor-card form-card">
        <div className="editor-card-head"><div><span className="editor-card-title">导入工单</span><span className="editor-card-subtitle">支持 .csv / .xlsx，单文件最多 500 行；phone 必填，customer_contact_id 留空自动生成</span></div></div>
        <div className="form-grid two">
          <label>工单文件<input ref={fileInputRef} className="file-input-hidden" aria-label="工单文件" type="file" accept=".csv,.xlsx" onChange={event => void onFileChange(event)} required /></label>
          <div className="upload-row">
            <button type="button" className="button" onClick={() => fileInputRef.current?.click()}>选择文件</button>
            <button type="button" className="button" onClick={downloadTemplate}>下载导入模板</button>
            <span className="file-name">{file ? file.name : '未选择文件'}</span>
          </div>
        </div>
        {previewing && <div className="empty-state">正在预检文件…</div>}
        {preview && <div className="import-preview">
          <p>共 {preview.total_rows} 行，可导入 {preview.valid_count} 条{preview.duplicates.length > 0 ? `，重复号码 ${preview.duplicates.length} 条（将跳过）` : ''}。</p>
          {preview.errors.length > 0 && <div className="alert error"><ul>{preview.errors.map((item, index) => <li key={index}>第 {item.row} 行{item.column ? `（${item.column}）` : ''}：{item.message}</li>)}</ul></div>}
          {(preview.sample ?? []).length > 0 && <table className="data-table"><thead><tr><th>源行号</th><th>号码尾号</th><th>工单号</th></tr></thead><tbody>{(preview.sample ?? []).map(item => <tr key={item.row}><td>{item.row}</td><td>••• {item.phone_last4}</td><td>{item.customer_contact_id || '自动生成'}</td></tr>)}</tbody></table>}
        </div>}
      </section>
      <section className="editor-card form-card">
        <div className="editor-card-head"><span className="editor-card-title">高级参数（可使用默认值）</span></div>
        <div className="form-grid two">
          <label>最大并发<input aria-label="最大并发" type="number" min="1" value={maxConcurrent} onChange={event => setMaxConcurrent(event.target.value)} /></label>
          <label>每分钟拨号<input aria-label="每分钟拨号" type="number" min="1" value={callsPerMinute} onChange={event => setCallsPerMinute(event.target.value)} /></label>
        </div>
      </section>
      <div className="heading-actions"><button className="button primary" type="submit" disabled={submitting || !selectedApp || !file}>{submitting ? '创建中…' : '创建并导入'}</button></div>
    </form>
  </div>;
}
