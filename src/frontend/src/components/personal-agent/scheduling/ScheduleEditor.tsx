import { useState, type ReactNode } from 'react';
import { Button, Input, Select, Switch } from 'antd';
import { ChevronDown } from 'lucide-react';
import { personalApi, errorText, type PersonalSchedule, type PersonalSchedulePatch } from '../api';
import { t } from '../../../i18n';

// Keep custom expressions intact: opening settings must never normalize a schedule into a different one.
const PRESETS: Record<string, string> = { '0 8 * * *': '每天 08:00', '0 8 * * 1-5': '工作日 08:00', '0 8 * * 1': '每周一 08:00', '0 * * * *': '每小时整点' };
const ONCE = 'once';
const CUSTOM = 'custom';

function Field({ label, children }: { label: string; children: ReactNode }) {
  return <label className="pa-field"><span>{label}</span>{children}</label>;
}

/** One schedule, edited in the side panel. The name, rule and time zone stay folded until needed. */
export function ScheduleEditor({ item, onClose, onSaved }: { item: PersonalSchedule; onClose: () => void; onSaved: () => Promise<void> }) {
  const originalTime = (item.run_at || item.next_run || '').slice(0, 16);
  const [form, setForm] = useState({ title: item.title, instruction: item.instruction, enabled: item.enabled !== false, recurring: !!item.cron,
    cron: item.cron || '', runAt: originalTime, timezone: item.timezone });
  const [more, setMore] = useState(!!item.cron && !PRESETS[item.cron]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const set = (patch: Partial<typeof form>) => { setForm(current => ({ ...current, ...patch })); setError(''); };

  async function save() {
    const missing = !form.title.trim() ? t('填写名称') : !form.instruction.trim() ? t('填写执行内容') : !form.timezone.trim() ? t('填写时区')
      : form.recurring && !form.cron.trim() ? t('请填写五段规则：分 时 日 月 周') : !form.recurring && !form.runAt ? t('请选择未来的时间') : '';
    if (missing) { setError(missing); return; }
    setSaving(true); setError('');
    const patch: PersonalSchedulePatch = { title: form.title.trim(), instruction: form.instruction.trim(), enabled: form.enabled, revision: item.revision ?? 0 };
    const zone = form.timezone.trim();
    // Send timing only when edited, so a text edit does not move the next occurrence.
    if (form.recurring !== !!item.cron || (form.recurring ? form.cron !== (item.cron || '') : form.runAt !== originalTime) || zone !== item.timezone) {
      patch.timezone = zone;
      patch.cron = form.recurring ? form.cron.trim() : '';
      patch.run_at = form.recurring ? '' : form.runAt;
    }
    try { await personalApi.updateSchedule(item.id, patch); await onSaved(); onClose(); }
    catch (exc) { setError(errorText(exc)); setSaving(false); }
  }
  const kind = !form.recurring ? ONCE : PRESETS[form.cron] ? form.cron : CUSTOM;
  return <div className="pa-card" role="group" aria-label={t('定时任务设置')} aria-busy={saving}>
    <header><b>{item.title}</b><Switch aria-label={t('启用定时任务')} checked={form.enabled} disabled={saving} onChange={enabled => set({ enabled })} /></header>
    <Input.TextArea aria-label={t('执行内容')} value={form.instruction} disabled={saving} maxLength={4000} autoSize={{ minRows: 2, maxRows: 8 }} onChange={event => set({ instruction: event.target.value })} />
    <Select aria-label={t('执行时间设置')} value={kind} disabled={saving} onChange={(value: string) => {
      if (value === ONCE) set({ recurring: false });
      else if (value === CUSTOM) { set({ recurring: true }); setMore(true); }
      else set({ recurring: true, cron: value });
    }} options={[...Object.entries(PRESETS).map(([value, label]) => ({ value, label: t(label) })), { value: ONCE, label: t('仅执行一次') }, { value: CUSTOM, label: PRESETS[form.cron] || !form.cron ? t('自定义规则') : form.cron }]} />
    {!form.recurring && <Input type="datetime-local" aria-label={t('执行时间')} value={form.runAt} disabled={saving} onChange={event => set({ runAt: event.target.value })} />}
    {more ? <>
      <Field label={t('名称')}><Input value={form.title} maxLength={100} disabled={saving} onChange={event => set({ title: event.target.value })} /></Field>
      {form.recurring && <Field label={t('重复规则（分 时 日 月 周）')}><Input value={form.cron} disabled={saving} onChange={event => set({ cron: event.target.value })} /></Field>}
      <Field label={t('时区')}><Input value={form.timezone} disabled={saving} onChange={event => set({ timezone: event.target.value })} /></Field>
    </> : <Button type="text" size="small" className="pa-more" onClick={() => setMore(true)}>{t('更多')}<ChevronDown /></Button>}
    {error && <span className="pa-error" role="alert">{error}</span>}
    <div className="pa-actions"><Button type="primary" loading={saving} onClick={() => void save()}>{t('保存')}</Button><Button type="text" disabled={saving} onClick={onClose}>{t('取消')}</Button></div>
  </div>;
}
