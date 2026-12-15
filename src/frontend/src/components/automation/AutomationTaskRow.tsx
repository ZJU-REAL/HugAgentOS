import { Button } from 'antd';
import { LoaderCircle, Pause, Play, Settings2, Trash2 } from 'lucide-react';
import { t } from '../../i18n';
import type { AutomationRun, AutomationTask } from '../../types';
import { formatShortDateTime } from '../../utils/date';
import { stripMarkdown } from '../../utils/markdown';
import { IconButton, MoreMenu, Row } from '../ui';
import { isRunActive, scheduleLabel } from './automationUtils';
import { canRun, confirmDeleteTask, taskName, toggleTask, triggerTask } from './taskActions';

interface Props {
  task: AutomationTask;
  latest?: AutomationRun;
  unread: boolean;
  onOpen: () => void;
  onSettings: () => void;
  /** 执行、暂停之后刷新执行记录 */
  onChanged: () => void;
}

export function AutomationTaskRow({ task, latest, unread, onOpen, onSettings, onChanged }: Props) {
  const running = !!latest && isRunActive(latest);
  const failed = task.status === 'disabled' || (!running && latest?.status === 'failed');
  const idle = !canRun(task) && !failed;
  const schedule = scheduleLabel(task) + (task.execution_location === 'local' ? t('，本机') : '');
  let detail = stripMarkdown(latest?.result_summary) || (task.run_count ? t('执行过 {n} 次', { n: task.run_count }) : t('暂无结果'));
  if (running) detail = t('执行中');
  else if (task.status === 'disabled') detail = t('连续失败 {n} 次，已停用', { n: task.consecutive_failures });
  else if (failed) detail = latest?.error_message || task.last_error || t('执行失败');
  else if (idle) detail = task.last_run_at ? t('上次执行：{time}', { time: formatShortDateTime(task.last_run_at) }) : schedule;
  else if (task.status === 'paused') detail = schedule;
  const act = async (action: Promise<boolean>) => { if (await action) onChanged(); };
  return <Row title={taskName(task)} error={failed} muted={task.status === 'paused' || idle} onClick={onOpen}
    detail={unread && !failed ? <span className="jx-taskList-unread">{detail}</span> : detail}
    end={running ? <LoaderCircle className="jx-spin" aria-label={t('执行中')} /> : task.status === 'paused' ? t('继续') : failed ? t('查看原因') : idle ? undefined : schedule}
    actions={<>
      {task.status === 'disabled' && <Button size="small" onClick={() => void act(toggleTask(task))}>{t('重新启用')}</Button>}
      {task.status === 'paused' && <Button size="small" onClick={() => void act(toggleTask(task))}>{t('继续')}</Button>}
      {task.status === 'active' && <Button size="small" onClick={() => void act(triggerTask(task))}>{t('执行一次')}</Button>}
      {task.status === 'active' && task.schedule_type !== 'manual' && <IconButton label={t('暂停')} icon={<Pause />} onClick={() => void act(toggleTask(task))} />}
      <MoreMenu items={[
        ...(task.status === 'paused' ? [{ key: 'run', icon: <Play />, label: t('执行一次'), onClick: () => void act(triggerTask(task)) }] : []),
        { key: 'settings', icon: <Settings2 />, label: t('设置'), onClick: onSettings },
        { type: 'divider' },
        { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: () => confirmDeleteTask(task) },
      ]} />
    </>} />;
}
