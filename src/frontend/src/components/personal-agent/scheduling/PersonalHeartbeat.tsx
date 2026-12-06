import { useCallback, useEffect, useState } from 'react';
import { Button, Input, Select, Tooltip, message } from 'antd';
import { Check, Pencil, Trash2 } from 'lucide-react';
import { SkeletonLines } from '../../common/LoadState';
import { IconButton, Row } from '../../ui';
import { personalApi, errorText, type HeartbeatOutcome, type HeartbeatUnavailable, type PersonalChannel, type PersonalHeartbeat as Heartbeat } from '../api';
import { when } from '../shared/when';
import { t } from '../../../i18n';

const CHECKLIST = '/workspace/HEARTBEAT.md';
/** channel_id that keeps proactive results in the web conversation only. An empty channel_id means automatic. */
const WEB_ONLY = 'none';
const TIMES = Array.from({ length: 48 }, (_, index) => {
  const value = String(Math.floor(index / 2)).padStart(2, '0') + ':' + (index % 2 ? '30' : '00');
  return { value, label: value };
});
const OUTCOMES: Record<HeartbeatOutcome, string> = {
  quiet: '无需提醒',
  alert: '已发送提醒',
  delegated: '已安排后台任务',
  duplicate: '与上次相同，未重复发送',
  failed: '检查失败，下次重试',
  stale: '等待超时，已跳过',
  skipped: '跳过',
  reported: '已发送汇总',
  nothing: '无需提醒',
  task_failed: '检查失败，下次重试',
};
const SKIPS: Record<string, string> = {
  empty_checklist: '清单为空，未检查',
  proactive_running: '上次检查未结束，已跳过',
  paused: '智能体已暂停，已跳过',
  busy: '正在回复消息，稍后检查',
  daily_limit: '今日次数已用完',
  no_permission: '没有使用权限',
};
const UNAVAILABLE: Record<HeartbeatUnavailable, string> = {
  email: '邮箱未绑定，不会检查邮件',
  channel: '无可用私聊，仅在此处显示',
};
const UNAVAILABLE_ORDER: HeartbeatUnavailable[] = ['email', 'channel'];

/** Every half hour except the other run's time: the morning and evening runs cannot be the same. */
function timesExcept(taken: string) {
  return TIMES.map(option => ({ ...option, disabled: option.value === taken }));
}

interface PersonalHeartbeatProps {
  heartbeat: Heartbeat;
  name: string;
  save: (patch: Record<string, unknown>) => Promise<void>;
  onChange: () => Promise<void>;
  onEmail: () => void;
  onChannels: () => void;
}

/** Reminders: the agent goes through HEARTBEAT.md each morning, evening and idle spell, and is quiet unless there is something to tell. */
export function PersonalHeartbeat({ heartbeat, name, save, onChange, onEmail, onChannels }: PersonalHeartbeatProps) {
  const [bots, setBots] = useState<PersonalChannel[]>([]);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { personalApi.channels().then(setBots).catch(() => setBots([])); }, []);
  const beat = (patch: Record<string, unknown>) => save({ heartbeat: patch });
  const hours = heartbeat.active_hours;
  // "Web only" is the owner's choice, not something missing: the backend's answer can lag the choice by half a minute.
  const unavailable = UNAVAILABLE_ORDER.filter(key => heartbeat.unavailable?.includes(key) && !(key === 'channel' && heartbeat.channel_id === WEB_ONLY));
  const last = heartbeat.last;
  const result = last && t(last.outcome === 'skipped' && last.reason ? SKIPS[last.reason] || OUTCOMES.skipped : OUTCOMES[last.outcome] || OUTCOMES.skipped);

  async function runNow() {
    setRunning(true); setError('');
    try { await personalApi.runHeartbeat(); message.success(t('{name} 已开始检查，有需要时会通知你', { name })); await onChange(); }
    catch (exc) { setError(errorText(exc)); }
    finally { setRunning(false); }
  }

  return <>
    <div className="pa-sentence">{t('每天')}
      <Select aria-label={t('早上时间')} value={hours.start} options={timesExcept(hours.end)} onChange={value => void beat({ active_hours: { ...hours, start: value } })} />{t('和')}
      <Select aria-label={t('晚上时间')} value={hours.end} options={timesExcept(hours.start)} onChange={value => void beat({ active_hours: { ...hours, end: value } })} />{t('检查，提醒发送到')}
      <Select aria-label={t('主动消息推送到')} popupMatchSelectWidth={false} value={heartbeat.channel_id || ''}
        options={[{ value: '', label: t('最近私聊的机器人') }, ...bots.map(bot => ({ value: bot.channel_id, label: bot.display_name || t('我的机器人') })), { value: WEB_ONLY, label: t('只在这里显示') }]}
        onChange={value => void beat({ channel_id: value || null })} />
    </div>
    {unavailable.map(key => <div className="pa-note" key={key} role="status"><span>{t(UNAVAILABLE[key])}</span>
      <Button size="small" onClick={key === 'email' ? onEmail : onChannels}>{key === 'email' ? t('绑定') : t('接入频道')}</Button></div>)}
    {(heartbeat.proactive?.backoff ?? 0) > 0 && <div className="pa-note" role="status">{t('近期提醒未获回应，已降低检查频率')}</div>}
    <section className="pa-block">
      <header><h2>{t('检查清单')}</h2>
        <Tooltip title={heartbeat.next_run ? t('下次 {time}', { time: when(heartbeat.next_run, true) }) : undefined}><Button size="small" loading={running} onClick={() => void runNow()}>{t('立即检查')}</Button></Tooltip></header>
      {error && <span className="pa-error" role="alert">{error}</span>}
      <Checklist />
    </section>
    {last && <section className="pa-block"><header><h2>{t('最近一次')}</h2></header>
      <div className="pa-last"><span>{when(last.at, true)}</span><span>{result}</span></div></section>}
  </>;
}

/** A line of the checklist file that is one thing to watch; anything else in the file is left alone. */
const ITEM = /^(\s*[-*]\s+(?:\[[ x]\]\s+)?)(.+)$/;

/** HEARTBEAT.md as a list: each line is one thing to watch, changed in place. */
function Checklist() {
  const [text, setText] = useState<string>();
  const [etag, setEtag] = useState<string>();
  const [editing, setEditing] = useState<{ line: number; text: string }>();
  const [added, setAdded] = useState('');
  const [saving, setSaving] = useState(false);
  const load = useCallback(async () => {
    // A missing file starts empty; saving creates it.
    try { const file = await personalApi.workspaceFile(CHECKLIST); setText(file.content || ''); setEtag(file.etag); }
    catch { setText(''); setEtag(undefined); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  if (text === undefined) return <SkeletonLines rows={4} />;
  const lines = text.split('\n');
  async function write(next: string[]) {
    setSaving(true);
    try { const file = await personalApi.saveWorkspaceFile(CHECKLIST, next.join('\n'), etag); setText(next.join('\n')); setEtag(file.etag); return true; }
    catch (exc) {
      const changed = exc instanceof Error && exc.message === 'File changed since it was opened';
      message.error(changed ? t('清单已被修改，已重新加载') : errorText(exc));
      if (changed) await load();
      return false;
    } finally { setSaving(false); }
  }
  async function commit() {
    if (!editing) return;
    const value = editing.text.trim();
    const prefix = ITEM.exec(lines[editing.line])?.[1] || '- ';
    if (!value || await write(lines.map((line, index) => index === editing.line ? prefix + value : line))) setEditing(undefined);
  }
  async function add() {
    const value = added.trim();
    if (!value) return;
    const body = lines.slice();
    while (body.length && !body[body.length - 1].trim()) body.pop();
    if (await write([...body, '- ' + value, ''])) setAdded('');
  }
  return <div className="pa-checklist" aria-busy={saving}>
    {lines.map((line, index) => {
      const item = ITEM.exec(line);
      if (!item) return null;
      if (editing?.line === index) return <div className="pa-inline" key={index}><Input autoFocus aria-label={t('检查事项')} value={editing.text} disabled={saving} onChange={event => setEditing({ line: index, text: event.target.value })}
        onPressEnter={() => void commit()} onKeyDown={event => { if (event.key === 'Escape') setEditing(undefined); }} /><IconButton label={t('保存')} icon={<Check />} disabled={saving} onClick={() => void commit()} /></div>;
      return <Row key={index} title={<span title={item[2]}>{item[2]}</span>} actions={<>
        <IconButton label={t('编辑')} icon={<Pencil />} onClick={() => setEditing({ line: index, text: item[2] })} />
        <IconButton label={t('删除')} icon={<Trash2 />} disabled={saving} onClick={() => void write(lines.filter((_, at) => at !== index))} /></>} />;
    })}
    <Input aria-label={t('添加事项')} placeholder={t('添加事项')} value={added} disabled={saving} onChange={event => setAdded(event.target.value)} onPressEnter={() => void add()} />
  </div>;
}
