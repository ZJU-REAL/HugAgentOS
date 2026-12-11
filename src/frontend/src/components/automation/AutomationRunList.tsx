import { Button } from 'antd';
import { LoaderCircle } from 'lucide-react';
import { useNow } from '../../hooks/useNow';
import { t } from '../../i18n';
import type { AutomationRun, AutomationTask } from '../../types';
import { formatDateKey, formatHourMinute } from '../../utils/date';
import { formatDayLabel } from '../../utils/listTime';
import { stripMarkdown } from '../../utils/markdown';
import { Blank, List, Row, Section } from '../ui';
import { formatRunClock, isRunActive } from './automationUtils';
import { taskName } from './taskActions';

const DISPLAY_LIMIT = 50;

interface Props {
  tasks: AutomationTask[];
  runs: Record<string, AutomationRun[]>;
  isUnread: (run: AutomationRun) => boolean;
  onOpen: (task: AutomationTask, run: AutomationRun) => void;
  onOpenTask: (task: AutomationTask) => void;
}

/** 所有任务的执行记录，按天分组；今天还没执行的排在最前。 */
export function AutomationRunList({ tasks, runs, isUnread, onOpen, onOpenTask }: Props) {
  const today = formatDateKey(useNow([tasks, runs]));
  const upcoming = tasks.filter(task => task.status === 'active' && task.next_run_at && formatDateKey(task.next_run_at) === today)
    .sort((a, b) => a.next_run_at!.localeCompare(b.next_run_at!));
  const days = new Map<string, Array<{ task: AutomationTask; run: AutomationRun }>>();
  tasks.flatMap(task => (runs[task.task_id] || []).map(run => ({ task, run })))
    .sort((a, b) => (b.run.started_at || '').localeCompare(a.run.started_at || '')).slice(0, DISPLAY_LIMIT)
    .forEach(entry => { const key = formatDateKey(entry.run.started_at); days.set(key, [...(days.get(key) || []), entry]); });
  if (!upcoming.length && !days.size) return <Blank title={t('暂无执行记录')} />;
  return <div className="jx-taskGroups">
    {upcoming.length > 0 && <Section title={t('即将执行')}><List stack boxed className="jx-taskList jx-taskList--runs">{upcoming.map(task =>
      <Row key={task.task_id} icon={formatHourMinute(task.next_run_at!)} title={taskName(task)} onClick={() => onOpenTask(task)} />)}</List></Section>}
    {[...days].map(([day, entries]) => <Section key={day} title={day === today ? t('今天') : formatDayLabel(entries[0].run.started_at)}>
      <List stack boxed className="jx-taskList jx-taskList--runs">{entries.map(({ task, run }) => {
        const running = isRunActive(run);
        const failed = run.status === 'failed';
        const text = running ? t('执行中') : failed ? run.error_message || t('执行失败') : stripMarkdown(run.result_summary) || t('已执行');
        return <Row key={run.run_id} icon={formatHourMinute(run.started_at)} title={taskName(task)} error={failed}
          detail={isUnread(run) && !failed ? <span className="jx-taskList-unread">{text}</span> : text} onClick={() => onOpen(task, run)}
          end={running ? <LoaderCircle className="jx-spin" aria-label={t('执行中')} /> : formatRunClock(run.duration_ms)}
          actions={run.chat_id ? <Button size="small" onClick={() => onOpen(task, run)}>{t('打开对话')}</Button> : undefined} />;
      })}</List>
    </Section>)}
  </div>;
}
