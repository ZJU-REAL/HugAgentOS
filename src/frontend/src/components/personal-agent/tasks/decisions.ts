import type { PersonalAttention, PersonalTask } from '../api';
import { personalApi } from '../api';
import { CHANNELS } from '../../../constants/channels';
import { t } from '../../../i18n';
import { attentionTasks, needsResultCheck, taskTitle } from './taskState';

export interface DecisionAction { label: string; primary?: boolean; run: () => Promise<unknown> }
/** One thing that waits for the owner. Approvals and questions carry their task; the rest is a line and what solves it. */
export interface Decision {
  key: string;
  kind: 'approval' | 'question' | 'check' | 'stopped' | 'turn' | 'delivery';
  title: string;
  detail?: string;
  task?: PersonalTask;
  actions?: DecisionAction[];
}

/** Everything that waits for the owner, in the order it should be dealt with. */
export function decisionsOf(tasks: PersonalTask[], attention: PersonalAttention | undefined, now: number): Decision[] {
  const waiting = attentionTasks(tasks, now);
  return [
    ...tasks.filter(task => task.pending_approval).map((task): Decision => ({ key: 'approval:' + task.pending_approval!.id, kind: 'approval', title: taskTitle(task), task })),
    ...waiting.filter(task => task.question).map((task): Decision => ({ key: 'question:' + task.id, kind: 'question', title: task.question!, task })),
    ...waiting.filter(task => !task.question).map((task): Decision => {
      const name = taskTitle(task).slice(0, 80);
      const actionId = needsResultCheck(task) ? task.uncertain_actions?.[0] : undefined;
      return actionId ? { key: 'check:' + task.id + actionId, kind: 'check', title: t('“{name}”是否已完成？', { name }), detail: task.waiting_reason, task, actions: [
        { label: t('已完成'), primary: true, run: () => personalApi.reconcile(task.id, actionId, 'executed') },
        { label: t('未完成'), run: () => personalApi.reconcile(task.id, actionId, 'not_executed') },
      ] } : { key: 'stopped:' + task.id, kind: 'stopped', title: name, detail: task.waiting_reason || t('需要处理'), task,
        actions: [{ label: t('重试'), primary: true, run: () => personalApi.retry(task.id) }] };
    }),
    ...(attention?.turns || []).map((turn): Decision => ({ key: 'turn:' + turn.message_id, kind: 'turn',
      title: turn.kind === 'task_event' ? t('“{text}”结果汇报失败', { text: turn.preview }) : t('“{text}”处理失败', { text: turn.preview }),
      actions: [{ label: t('重新处理'), primary: true, run: () => personalApi.reprocess(turn.message_id) }] })),
    ...(attention?.deliveries || []).map((item): Decision => {
      const channel = CHANNELS.find(entry => entry.type === item.channel_type);
      return { key: 'delivery:' + item.message_id, kind: 'delivery',
        title: t('“{text}”未能发送到{channel}', { text: item.preview, channel: channel ? t(channel.label) : t('渠道') }),
        actions: [{ label: t('重新发送'), primary: true, run: () => personalApi.retryDelivery(item.message_id) }] };
    }),
  ];
}
