import { message } from 'antd';
import { t } from '../../i18n';
import { useAutomationStore } from '../../stores/automationStore';
import type { AutomationTask, AutomationRun } from '../../types';
import { confirmDanger } from '../ui';
import { prepareRunChat } from '../../stores/automationChatStore';
import { pathForPanel, pathForAutomationChat, navigateTo } from '../../routing/navigation';

export const taskName = (task: AutomationTask) => task.name || task.prompt?.slice(0, 40) || t('未命名任务');
/** 还能执行的任务；已停用、已完成、已过期的不能。 */
export const canRun = (task: AutomationTask) => task.status === 'active' || task.status === 'paused';

/** 返回是否成功，调用方据此刷新自己的数据。 */
export async function triggerTask(task: AutomationTask): Promise<boolean> {
  try { await useAutomationStore.getState().triggerNow(task.task_id); message.success(t('已触发执行')); return true; }
  catch { message.error(t('触发失败')); return false; }
}

/** 暂停、继续，或重新启用连续失败后停掉的任务。 */
export async function toggleTask(task: AutomationTask): Promise<boolean> {
  try {
    await useAutomationStore.getState().togglePause(task);
    message.success(task.status === 'active' ? t('已暂停') : task.status === 'disabled' ? t('已重新启用') : t('已恢复'));
    return true;
  } catch { message.error(t('操作失败')); return false; }
}

export function confirmDeleteTask(task: AutomationTask, onDeleted?: () => void) {
  confirmDanger({
    title: t('删除“{name}”？', { name: taskName(task) }),
    content: t('删除后不再执行。'),
    onOk: async () => {
      try { await useAutomationStore.getState().removeTask(task.task_id); onDeleted?.(); }
      catch (error) { message.error(t('删除失败')); throw error; }
    },
  });
}

export function openTaskRun(task: AutomationTask, run: AutomationRun, replace = false) {
  if (!run.chat_id) { navigateTo(pathForPanel('automation', task.task_id)); return; }
  prepareRunChat(task.task_id, taskName(task), run);
  navigateTo(pathForAutomationChat(task.task_id, run.chat_id), { replace });
}
