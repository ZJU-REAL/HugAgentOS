import { useEffect } from 'react';
import { Button } from 'antd';
import { t } from '../../i18n';
import { navigateTo, pathForPanel } from '../../routing/navigation';
import { SkeletonLines } from '../common/LoadState';
import { Blank } from '../ui';
import AutomationTaskRail from './AutomationTaskRail';
import { canRun, triggerTask, openTaskRun } from './taskActions';
import { useTaskRailStore } from './taskRailStore';
import { useAutomationTask } from './useAutomationTask';

/** 任务地址：有结果就直接进最近一次的对话，还没有结果时停在这里。 */
export function AutomationTaskPage({ taskId }: { taskId: string }) {
  const { task, runs, loading, reload } = useAutomationTask(taskId);
  const latest = runs.find(run => run.chat_id);
  useEffect(() => {
    if (task && latest) openTaskRun(task, latest, true);
    // 还没有结果时，「以前」是空的
    else if (task) useTaskRailStore.setState({ tab: 'settings' });
  }, [task, latest]);
  if (latest || (loading && !task)) return <div className="jx-page"><SkeletonLines rows={4} /></div>;
  if (!task) return <div className="jx-page"><Blank title={t('该任务已删除')} action={<Button onClick={() => navigateTo(pathForPanel('automation'))}>{t('全部任务')}</Button>} /></div>;
  const run = async () => { if (await triggerTask(task)) void reload(); };
  return <div className="jx-taskDetail">
    <div className="jx-taskDetail-empty"><Blank title={t('暂无结果')} action={canRun(task) && <Button onClick={() => void run()}>{t('执行一次')}</Button>} /></div>
    <AutomationTaskRail taskId={taskId} />
  </div>;
}
