import { useEffect, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { Button, Segmented } from 'antd';
import { History, LoaderCircle, Pause, Play, X } from 'lucide-react';
import { usePortalHost } from '../../hooks/usePortalHost';
import { t } from '../../i18n';
import { navigateTo, pathForPanel } from '../../routing/navigation';
import { useAutomationChatStore } from '../../stores/automationChatStore';
import type { AutomationRun } from '../../types';
import { formatDayLabel } from '../../utils/listTime';
import { stripMarkdown } from '../../utils/markdown';
import { SkeletonLines } from '../common/LoadState';
import { AskCard, Blank, FrameTop, IconButton, List, Row } from '../ui';
import { AutomationTaskSettings } from './AutomationTaskSettings';
import { isRunActive, scheduleLabel } from './automationUtils';
import { canRun, confirmDeleteTask, taskName, toggleTask, triggerTask } from './taskActions';
import { useTaskRailStore, type TaskRailTab } from './taskRailStore';
import { useAutomationTask } from './useAutomationTask';
import '../../styles/automation.css';

const TABS: Array<[TaskRailTab, string]> = [['history', t('历史')], ['settings', t('设置')]];

/** 任务工具放到顶条上。结果对话的顶条已经有标题和对话自己的工具，任务工具排在它们前面。 */
function TaskTop({ inChat, children }: { inChat: boolean; children: ReactNode }) {
  const host = usePortalHost(() => {
    if (!inChat) return null;
    const tools = document.querySelector('.jx-chatTopbarTools');
    // 手机上对话工具是收起来的，直接放进顶条。
    return tools?.getClientRects().length ? tools : document.querySelector('.jx-chatTopbar');
  }, inChat);
  if (!inChat) return <FrameTop>{children}</FrameTop>;
  return host && createPortal(<div className="jx-taskTop">{children}</div>, host);
}

function RunHistory({ runs, chatId, onOpen }: { runs: AutomationRun[]; chatId?: string; onOpen: (run: AutomationRun) => void }) {
  if (!runs.length) return <Blank title={t('暂无结果')} />;
  return <List className="jx-taskHistory">{runs.map(run => {
    const failed = run.status === 'failed';
    const running = isRunActive(run);
    return <Row key={run.run_id} icon={formatDayLabel(run.started_at)} selected={!!chatId && run.chat_id === chatId}
      title={<span className={failed ? 'is-error' : undefined}>{running ? t('执行中') : failed ? run.error_message || t('执行失败') : stripMarkdown(run.result_summary) || t('已执行')}</span>}
      end={running ? <LoaderCircle className="jx-spin" aria-label={t('执行中')} /> : undefined}
      onClick={run.chat_id ? () => onOpen(run) : undefined} />;
  })}</List>;
}

/** 定时任务结果旁边的栏：以前的结果和任务设置。没有 chatId 表示任务还没有可看的结果。 */
export default function AutomationTaskRail({ taskId, chatId }: { taskId: string; chatId?: string }) {
  const { task, setTask, runs, loading, error, reload } = useAutomationTask(taskId);
  const { tab, open, show, toggle } = useTaskRailStore();
  const setGroupRuns = useAutomationChatStore(s => s.setRuns);
  useEffect(() => {
    if (useAutomationChatStore.getState().activeGroup?.taskId === taskId) setGroupRuns(runs);
  }, [runs, taskId, setGroupRuns]);
  const openRun = (run: AutomationRun) => useAutomationChatStore.getState().enterAutomationChat(taskId, task ? taskName(task) : '', runs, run.run_id);
  const act = async (action: Promise<boolean>) => { if (await action) void reload(); };
  let pane: ReactNode = <SkeletonLines rows={5} />;
  if (task) pane = <>
    {task.status === 'disabled' && <AskCard title={t('{name}连续失败 {n} 次，已停用', { name: taskName(task), n: task.consecutive_failures })} actions={<>
      <Button type="primary" onClick={() => void act(toggleTask(task))}>{t('重新启用')}</Button>
      {tab !== 'settings' && <Button onClick={() => show('settings')}>{t('修改设置')}</Button>}
    </>}>{task.last_error}</AskCard>}
    {tab === 'settings' ? <AutomationTaskSettings key={task.task_id} task={task} onSaved={setTask} onDelete={() => confirmDeleteTask(task, () => navigateTo(pathForPanel('automation')))} /> : <RunHistory runs={runs} chatId={chatId} onOpen={openRun} />}
  </>;
  else if (!loading) pane = <Blank error title={t('任务加载失败')} detail={error} onRetry={() => void reload()} />;
  return <>
    {task && <TaskTop inChat={!!chatId}>
      {!chatId && <span>{taskName(task)}</span>}
      <span className="jx-taskTop-schedule">{scheduleLabel(task)}</span>
      {canRun(task) && <Button type="text" size="small" icon={<Play />} onClick={() => void act(triggerTask(task))}>{t('执行一次')}</Button>}
      {canRun(task) && task.schedule_type !== 'manual' && <Button type="text" size="small" icon={task.status === 'active' ? <Pause /> : <Play />}
        onClick={() => void act(toggleTask(task))}>{task.status === 'active' ? t('暂停') : t('继续')}</Button>}
      <IconButton label={t('历史与设置')} active={open} icon={<History />} onClick={toggle} />
    </TaskTop>}
    {open && <aside className="jx-projectRail jx-taskRail" aria-label={t('任务')}>
      <header className="jx-taskRail-head">
        <Segmented value={tab} onChange={show} options={TABS.map(([value, label]) => ({ value, label }))} />
        <IconButton label={t('收起')} icon={<X />} onClick={toggle} />
      </header>
      <div className="jx-projectRail-pane">{pane}</div>
    </aside>}
  </>;
}
