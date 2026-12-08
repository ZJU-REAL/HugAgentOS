import { useEffect, useState } from 'react';
import { Button, Form, Input, Modal, Select, message } from 'antd';
import { ChevronRight } from 'lucide-react';
import { useResetOnChange } from '../../hooks/useResetOnChange';
import { createAutomation, listChannelConversations, type ChannelConversation } from '../../api';
import { t } from '../../i18n';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { useProjectStore } from '../../stores/projectStore';
import { LocalTag, LocationNote, LocationSwitch } from '../desktop/hybrid/LocationSwitch';
import { projectKindIcon } from '../projects/projectKindIcon';
import { availableTimezones, currentTimezone, defaultExecutionLocation, executionLocationError, type ExecutionLocation } from './automationLocation';
import type { AutomationPreset } from './automationPresets';
import { channelKey, channelTargetOptions, formatTimezone } from './automationUtils';
import { ScheduleSelector } from './ScheduleSelector';
import { isOnceScheduleExpired, type ScheduleValue } from './scheduleTime';

/**
 * 新建定时任务。「什么时候」和「每次做什么」分开填：
 * 内容会在每次到点时原样交给智能体执行，所以里面不该再写「每天 / 定时」。
 */
function CreateTaskForm({ preset, onCancel, onCreated }: { preset?: AutomationPreset | null; onCancel: () => void; onCreated: () => void }) {
  const deployment = useDeploymentModeStore();
  const { list: projects, currentProject, fetchProjects } = useProjectStore();
  const dual = deployment.provisionMode === 'dual';
  const [name, setName] = useState(preset?.title || '');
  const [prompt, setPrompt] = useState(preset?.prompt || '');
  const [note, setNote] = useState('');
  const [schedule, setSchedule] = useState<ScheduleValue>({ schedule_type: 'recurring', cron_expression: preset?.cron || '0 9 * * *' });
  const [timezone, setTimezone] = useState(currentTimezone);
  const [location, setLocation] = useState<ExecutionLocation>(() => defaultExecutionLocation(deployment.provisionMode, currentProject?.kind));
  const [projectId, setProjectId] = useState(currentProject?.project_id);
  const [channels, setChannels] = useState<ChannelConversation[]>([]);
  const [target, setTarget] = useState('inapp');
  const [moreOpen, setMoreOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { void fetchProjects(); }, [fetchProjects]);
  useResetOnChange([location, dual], () => { setChannels([]); setTarget('inapp'); });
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
  const blocked = !name.trim() || !prompt.trim() || !!locationError || expired || notReady;
  const submit = async () => {
    if (blocked || busy) return;
    setBusy(true);
    setError('');
    try {
      await createAutomation({
        task_type: 'prompt', execution_location: location, project_id: projectId, timezone, prompt: prompt.trim(),
        cron_expression: schedule.cron_expression, schedule_type: schedule.schedule_type,
        name: name.trim(), description: note.trim() || undefined,
        channel_id: channel?.channel_id, conversation_id: channel?.conversation_id,
      });
      message.success(t('定时任务创建成功'));
      onCreated();
    } catch (failure) { setError((failure as Error)?.message || t('创建失败')); setBusy(false); }
  };

  return <Form layout="vertical" className="jx-taskCreateForm" onFinish={() => void submit()}>
    <Form.Item label={t('任务名称')} required>
      <Input autoFocus aria-label={t('任务名称')} value={name} maxLength={200} placeholder={t('例如：客户投诉汇总')} onChange={event => setName(event.target.value)} />
    </Form.Item>
    <Form.Item label={t('执行时间')} required>
      <ScheduleSelector value={schedule} onChange={setSchedule} timezone={timezone} />
    </Form.Item>
    <Form.Item label={t('每次执行的内容')} required>
      <Input.TextArea aria-label={t('每次执行的内容')} value={prompt} maxLength={5000} autoSize={{ minRows: 4, maxRows: 10 }}
        placeholder={t('到点后智能体按这段内容执行一次，时间已在上面设置，不用再写“每天”“定时”。\n例如：汇总前一天的客户投诉，按问题类型分类，列出需要跟进的事项')} onChange={event => setPrompt(event.target.value)} />
    </Form.Item>
    <Form.Item label={t('发送到')}>
      <Select aria-label={t('发送到')} value={target} onChange={setTarget} popupMatchSelectWidth={false}
        options={channelTargetOptions(channels)} />
    </Form.Item>
    <Button type="text" size="small" className={`jx-taskCreateForm-moreToggle${moreOpen ? ' is-open' : ''}`} aria-expanded={moreOpen}
      onClick={() => setMoreOpen(value => !value)}>{t('更多设置')}<ChevronRight /></Button>
    {moreOpen && <div className="jx-taskCreateForm-more">
      {deployment.isDesktop && dual && <Form.Item label={t('执行位置')}>
        <LocationSwitch label={t('执行位置')} value={location} onChange={setLocation} />
        {location === 'local' && !locationError && <LocationNote><LocalTag name={project?.name} />{t('执行时需保持本机开机')}</LocationNote>}
      </Form.Item>}
      <Form.Item label={t('关联项目')} extra={project?.local_path}>
        <Select allowClear aria-label={t('关联项目')} value={projectId} onChange={setProjectId} placeholder={t('无')}
          options={projects.map(item => {
            const text = item.name + (item.kind === 'local' ? t('，本机') : '');
            // Only local + cloud mode marks where each project lives.
            const icon = projectKindIcon(item.kind, undefined, { 'aria-hidden': true });
            return { value: item.project_id, label: icon ? <span className="jx-projectKindLabel">{icon}{text}</span> : text };
          })} />
      </Form.Item>
      <Form.Item label={t('时区')}>
        <Select showSearch aria-label={t('时区')} value={timezone} onChange={setTimezone}
          options={availableTimezones().map(value => ({ value, label: formatTimezone(value) }))} />
      </Form.Item>
      <Form.Item label={t('备注')}>
        <Input aria-label={t('备注')} value={note} maxLength={500} onChange={event => setNote(event.target.value)} />
      </Form.Item>
    </div>}
    {problem && <div className="jx-taskCreateForm-error" role="alert">{problem}</div>}
    <div className="jx-taskCreateForm-actions">
      <Button type="text" onClick={onCancel} disabled={busy}>{t('取消')}</Button>
      <Button type="primary" htmlType="submit" loading={busy} disabled={blocked}>{t('创建')}</Button>
    </div>
  </Form>;
}

/** preset：从首页「推荐任务」卡片进来时的预填值，空则是空白表单。 */
export function AutomationCreateModal({ open, preset, onClose, onCreated }: { open: boolean; preset?: AutomationPreset | null; onClose: () => void; onCreated: () => void }) {
  return <Modal open={open} title={t('新建定时任务')} footer={null} width={600} centered destroyOnHidden
    mask={{ closable: false }} onCancel={onClose}>
    <CreateTaskForm preset={preset} onCancel={onClose} onCreated={onCreated} />
  </Modal>;
}
