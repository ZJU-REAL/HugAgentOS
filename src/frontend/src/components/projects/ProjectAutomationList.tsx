import { useEffect, useRef, useState } from 'react';
import { Button, message } from 'antd';
import { LoaderCircle, Settings2 } from 'lucide-react';
import { getAutomationRuns } from '../../api';
import { navigateTo, pathForAutomationChat, pathForPanel } from '../../routing/navigation';
import { prepareRunChat } from '../../stores/automationChatStore';
import type { AutomationTask, ProjectDetail } from '../../types';
import { formatMonthDayTime } from '../../utils/date';
import { stripMarkdown } from '../../utils/markdown';
import { isRunActive } from '../automation/automationUtils';
import { SkeletonLines } from '../common/LoadState';
import { Blank, IconButton, List, Row } from '../ui';
import type { useProjectAutomations } from './useProjectAutomations';
import { t } from '../../i18n';

export default function ProjectAutomationList({ project, automations }: { project: ProjectDetail; automations: ReturnType<typeof useProjectAutomations> }) {
  const { entries, loading, error, reload } = automations;
  const [openingId, setOpeningId] = useState('');
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const openLatest = async (task: AutomationTask) => {
    if (openingId) return;
    setOpeningId(task.task_id);
    try {
      // 点开时再问一次，免得打开的是旧结果。
      const [latest] = await getAutomationRuns(task.task_id, 1);
      if (!mounted.current) return;
      if (!latest?.chat_id) { navigateTo(pathForPanel('automation', task.task_id)); return; }
      prepareRunChat(task.task_id, task.name || t('定时任务'), latest, { projectId: project.project_id, projectName: project.name });
      navigateTo(pathForAutomationChat(task.task_id, latest.chat_id));
    } catch (failure) {
      if (mounted.current) message.error(failure instanceof Error ? failure.message : t('加载失败'));
    } finally { if (mounted.current) setOpeningId(''); }
  };
  if (loading && !entries.length) return <SkeletonLines rows={3} />;
  return <>
    {error && <Blank error title={error} onRetry={() => void reload()} />}
    {!entries.length && !error && <Blank title={t('该项目暂无定时任务')} />}
    <List cols boxed className="jx-projectTasks">{entries.map(({ task, latest, error: failure }) => {
      const running = !!latest && isRunActive(latest);
      const failed = !!failure || latest?.status === 'failed';
      const text = failure || (running ? t('执行中') : latest ? latest.error_message || stripMarkdown(latest.result_summary) || t('已执行')
        : task.next_run_at ? t('首次执行：{time}', { time: formatMonthDayTime(task.next_run_at).slice(0, -3).replace('/', '-') }) : t('暂无结果'));
      return <Row key={task.task_id} title={task.name || t('未命名任务')} detail={text} error={failed} onClick={() => void openLatest(task)}
        end={running ? <LoaderCircle className="jx-spin" aria-label={t('执行中')} /> : undefined}
        actions={<>
          {failure ? <Button size="small" onClick={() => void reload()}>{t('重试')}</Button>
            : latest && <Button size="small" loading={openingId === task.task_id} onClick={() => void openLatest(task)}>{failed ? t('查看原因') : t('查看结果')}</Button>}
          <IconButton label={t('任务设置')} icon={<Settings2 />} onClick={() => navigateTo(pathForPanel('automation', task.task_id))} />
        </>} />;
    })}</List>
  </>;
}
