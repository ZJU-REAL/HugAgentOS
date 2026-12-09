import { useEffect, useState } from 'react';
import { Button, Input, Select, message } from 'antd';
import { Trash2 } from 'lucide-react';
import { listChannelConversations, type ChannelConversation } from '../../api';
import { t } from '../../i18n';
import { useAutomationStore } from '../../stores/automationStore';
import type { AutomationTask } from '../../types';
import { APP_TIMEZONE, formatDateKey, formatShortDateTime } from '../../utils/date';
import { channelConversationLabel, formatTimezone } from './automationUtils';
import { ScheduleSelector } from './ScheduleSelector';
import { isOnceScheduleExpired } from './scheduleTime';

const draftOf = (task: AutomationTask) => ({
  name: task.name || '',
  prompt: task.prompt || '',
  description: task.description || '',
  schedule: { schedule_type: task.schedule_type || 'recurring', cron_expression: task.cron_expression },
  target: task.channel_id && task.conversation_id ? `${task.channel_id}|${task.conversation_id}` : 'inapp',
});

/** 任务设置直接在原地改，有改动才出现保存。 */
export function AutomationTaskSettings({ task, onSaved, onDelete }: { task: AutomationTask; onSaved: (task: AutomationTask) => void; onDelete: () => void }) {
  const [draft, setDraft] = useState(() => draftOf(task));
  const [channels, setChannels] = useState<ChannelConversation[]>([]);
  const [saving, setSaving] = useState(false);
  useEffect(() => { listChannelConversations().then(setChannels, () => { /* 没有渠道会话时只有站内 */ }); }, []);
  const set = (patch: Partial<typeof draft>) => setDraft(current => ({ ...current, ...patch }));
  const initial = draftOf(task);
  const changed = JSON.stringify(draft) !== JSON.stringify(initial);
  const save = async () => {
    const scheduleChanged = JSON.stringify(draft.schedule) !== JSON.stringify(initial.schedule);
    if (scheduleChanged && isOnceScheduleExpired(draft.schedule, task.timezone)) { message.error(t('执行时间已过，请重新选择一个未来的时间')); return; }
    const [channelId, conversationId] = draft.target === 'inapp' ? [null, null] : draft.target.split(/\|(.*)/s);
    setSaving(true);
    try {
      const updated = await useAutomationStore.getState().updateTask(task.task_id, {
        name: draft.name.trim(), description: draft.description.trim(),
        prompt: task.task_type === 'prompt' ? draft.prompt.trim() : undefined,
        ...draft.schedule, channel_id: channelId, conversation_id: conversationId,
      });
      setDraft(draftOf(updated));
      onSaved(updated);
      message.success(t('已保存'));
    } catch (error) { message.error((error as Error)?.message || t('保存失败')); } finally { setSaving(false); }
  };
  const known = channels.map(item => ({ value: `${item.channel_id}|${item.conversation_id}`, label: channelConversationLabel(item) }));
  const targets = [{ value: 'inapp', label: t('站内') }, ...known];
  if (!targets.some(item => item.value === draft.target)) targets.push({ value: draft.target, label: `${t('渠道会话')} ${task.conversation_id}` });
  const field = (label: string, value: React.ReactNode) => <div className="jx-taskSettings-row"><span>{label}</span><div>{value}</div></div>;
  return <div className="jx-taskSettings">
    {task.task_type === 'prompt' && <Input.TextArea aria-label={t('提示词')} value={draft.prompt} maxLength={5000} autoSize={{ minRows: 5, maxRows: 14 }} onChange={event => set({ prompt: event.target.value })} />}
    {changed && <div className="jx-taskSettings-actions">
      <Button type="text" size="small" disabled={saving} onClick={() => setDraft(initial)}>{t('取消')}</Button>
      <Button type="primary" size="small" loading={saving} disabled={!draft.name.trim() || (task.task_type === 'prompt' && !draft.prompt.trim())} onClick={() => void save()}>{t('保存')}</Button>
    </div>}
    {field(t('名称'), <Input variant="borderless" aria-label={t('任务名称')} value={draft.name} maxLength={200} onChange={event => set({ name: event.target.value })} />)}
    {field(t('时间'), <ScheduleSelector value={draft.schedule} onChange={schedule => set({ schedule })} timezone={task.timezone} />)}
    {task.next_run_at && task.status === 'active' && field(t('下次'), formatShortDateTime(task.next_run_at))}
    {field(t('发送到'), <Select aria-label={t('发送到')} value={draft.target} onChange={target => set({ target })} options={targets} popupMatchSelectWidth={false} />)}
    {task.project_name && field(t('项目'), <span title={task.project_local_path}>{task.project_name}</span>)}
    {task.project_local_path && field(t('目录'), task.project_local_path)}
    {field(t('执行位置'), [task.execution_location === 'local' ? t('本机') : t('云端'), task.device_name].filter(Boolean).join(t('，')))}
    {field(t('时区'), formatTimezone(task.timezone || APP_TIMEZONE))}
    {field(t('备注'), <Input variant="borderless" aria-label={t('备注')} placeholder={t('无')} value={draft.description} maxLength={500} onChange={event => set({ description: event.target.value })} />)}
    {field(t('执行次数'), t('{n} 次，创建于 {date}', { n: task.run_count, date: formatDateKey(task.created_at) }))}
    <Button type="text" size="small" className="jx-taskSettings-delete" icon={<Trash2 />} onClick={onDelete}>{t('删除任务')}</Button>
  </div>;
}
