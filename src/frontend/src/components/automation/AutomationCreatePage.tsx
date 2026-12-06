import { useEffect, useState } from 'react';
import { Button, Dropdown, Input, Popover, Select, Tooltip, message } from 'antd';
import { Check, Clock, Laptop, MessageSquare, Send, Settings2 } from 'lucide-react';
import { useResetOnChange } from '../../hooks/useResetOnChange';
import { createAutomation, listChannelConversations, type ChannelConversation } from '../../api';
import { t } from '../../i18n';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { useProjectStore } from '../../stores/projectStore';
import { DraftCard, DraftChip } from '../ui/DraftCard';
import { LocalTag, LocationNote, LocationSwitch } from '../desktop/hybrid/LocationSwitch';
import { List, Page, Row } from '../ui';
import { availableTimezones, currentTimezone, defaultExecutionLocation, executionLocationError, type ExecutionLocation } from './automationLocation';
import { AUTOMATION_PRESETS } from './automationPresets';
import { channelConversationLabel, cronToHumanReadable, formatTimezone, scheduleLabel } from './automationUtils';
import { ScheduleSelector } from './ScheduleSelector';
import { isOnceScheduleExpired, type ScheduleValue } from './scheduleTime';
import { startAutomationCreationInChat } from './startAutomationCreation';

const channelKey = (item: ChannelConversation) => `${item.channel_id}|${item.conversation_id}`;

/** 写清楚要做什么、什么时候做就能建；发到哪、在哪执行都有默认值。 */
export function AutomationCreatePage({ onClose, onCreated }: { onClose: () => void; onCreated: () => void }) {
  const deployment = useDeploymentModeStore();
  const { list: projects, currentProject, fetchProjects } = useProjectStore();
  const dual = deployment.provisionMode === 'dual';
  const [name, setName] = useState('');
  const [prompt, setPrompt] = useState('');
  const [note, setNote] = useState('');
  const [schedule, setSchedule] = useState<ScheduleValue>({ schedule_type: 'recurring', cron_expression: '0 9 * * *' });
  const [timezone, setTimezone] = useState(currentTimezone);
  const [location, setLocation] = useState<ExecutionLocation>(() => defaultExecutionLocation(deployment.provisionMode, currentProject?.kind));
  const [projectId, setProjectId] = useState(currentProject?.project_id);
  const [channels, setChannels] = useState<ChannelConversation[]>([]);
  const [target, setTarget] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { void fetchProjects(); }, [fetchProjects]);
  useResetOnChange([location, dual], () => { setChannels([]); setTarget(''); });
  useEffect(() => {
    let active = true;
    listChannelConversations(location === 'local' && dual ? 'local' : undefined)
      .then(result => { if (active) setChannels(result); }, () => { /* 本机社区版可能没有消息渠道 */ });
    return () => { active = false; };
  }, [location, dual]);

  const project = projects.find(item => item.project_id === projectId) || (currentProject?.project_id === projectId ? currentProject : undefined);
  const channel = channels.find(item => channelKey(item) === target);
  const locationError = executionLocationError(location, project?.kind, prompt);
  const expired = isOnceScheduleExpired(schedule, timezone);
  const notReady = location === 'local' && dual && !deployment.localReady;
  const problem = locationError || (expired && t('执行时间已过，请重新选择一个未来的时间')) || (notReady && t('本机服务尚未就绪，请稍后重试')) || error;
  const blocked = !prompt.trim() || !!locationError || expired || notReady || busy;
  const submit = async () => {
    if (blocked) return;
    setBusy(true);
    setError('');
    try {
      await createAutomation({
        task_type: 'prompt', execution_location: location, project_id: projectId, timezone, prompt: prompt.trim(),
        cron_expression: schedule.cron_expression, schedule_type: schedule.schedule_type,
        // 没起名字就用内容的开头
        name: name.trim() || prompt.trim().split('\n')[0].slice(0, 20), description: note.trim() || undefined,
        channel_id: channel?.channel_id, conversation_id: channel?.conversation_id,
      });
      message.success(t('定时任务创建成功'));
      onCreated();
    } catch (failure) { setError((failure as Error)?.message || t('创建失败')); setBusy(false); }
  };
  const inChat = () => void startAutomationCreationInChat().catch(failure => setError((failure as Error)?.message || t('创建失败')));
  const mark = (on: boolean) => on ? <Check /> : undefined;

  const more = <div className="jx-taskMore">
    <div><span>{t('执行位置')}</span>{deployment.isDesktop && dual
      ? <LocationSwitch label={t('执行位置')} value={location} onChange={setLocation} />
      : <span>{location === 'local' ? t('本机') : t('云端')}</span>}</div>
    {/* 位置不对的原因已在卡片下方红字里，这里只补本机执行的前提 */}
    {dual && location === 'local' && !locationError && <LocationNote><LocalTag name={project?.name} />{t('执行时需保持本机开机')}</LocationNote>}
    <div><span>{t('项目')}</span><Select variant="borderless" allowClear aria-label={t('关联项目')} value={projectId} onChange={setProjectId} placeholder={t('无')}
      options={projects.map(item => ({ value: item.project_id, label: item.name + (item.kind === 'local' ? t('，本机') : '') }))} /></div>
    {project?.local_path && <div><span>{t('目录')}</span><span title={project.local_path}>{project.local_path}</span></div>}
    <div><span>{t('时区')}</span><Select variant="borderless" showSearch aria-label={t('时区')} value={timezone} onChange={setTimezone}
      options={availableTimezones().map(value => ({ value, label: formatTimezone(value) }))} /></div>
    <div><span>{t('备注')}</span><Input aria-label={t('备注')} value={note} maxLength={500} onChange={event => setNote(event.target.value)} /></div>
  </div>;

  return <Page className="jx-taskCreate" onBack={onClose}>
    <DraftCard title={name} titlePlaceholder={t('任务名称')} onTitleChange={setName} titleMaxLength={200}
      body={prompt} bodyPlaceholder={t('描述任务内容，例如：每天汇总前一天的客户投诉')} onBodyChange={setPrompt} bodyMaxLength={5000}
      error={problem || undefined} onSubmit={() => void submit()}
      chips={<>
        <Popover trigger="click" placement="bottomLeft" arrow={false} content={<ScheduleSelector value={schedule} onChange={setSchedule} timezone={timezone} />}>
          <DraftChip icon={<Clock />}>{scheduleLabel(schedule)}</DraftChip>
        </Popover>
        <Dropdown trigger={['click']} menu={{ items: [
          { key: 'inapp', label: t('站内'), extra: mark(!channel), onClick: () => setTarget('') },
          ...(channels.length ? [{ type: 'divider' as const }] : []),
          ...channels.map(item => ({ key: channelKey(item), label: channelConversationLabel(item), extra: mark(item === channel), onClick: () => setTarget(channelKey(item)) })),
        ] }}><DraftChip icon={<Send />}>{channel ? channelConversationLabel(channel) : t('站内')}</DraftChip></Dropdown>
        <Popover trigger="click" placement="bottomLeft" arrow={false} content={more}>
          {location === 'local' ? <Tooltip title={t('执行时需保持本机开机')}><DraftChip icon={<Laptop />}>{[t('本机'), project?.name].filter(Boolean).join(t('，'))}</DraftChip></Tooltip>
            : <DraftChip icon={<Settings2 />}>{project?.name || t('更多')}</DraftChip>}
        </Popover>
      </>}
      actions={<>
        <Button type="text" icon={<MessageSquare />} onClick={inChat}>{t('通过对话创建')}</Button>
        <Button type="primary" disabled={blocked && !busy} loading={busy} onClick={() => void submit()}>{t('新建')}</Button>
      </>} />
    {!prompt && <List className="jx-taskPresets">{AUTOMATION_PRESETS.map(preset => <Row key={preset.id} icon={cronToHumanReadable(preset.cron)} title={preset.title}
      onClick={() => { setName(preset.title); setPrompt(preset.prompt); setSchedule({ schedule_type: 'recurring', cron_expression: preset.cron }); }} />)}</List>}
  </Page>;
}
