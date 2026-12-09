import { useState } from 'react';
import { Button } from 'antd';
import { AskCard, Blank, Row, Section } from '../../ui';
import { personalApi, type PersonalTask } from '../api';
import { when } from '../shared/when';
import { t } from '../../../i18n';
import { isTerminal, needsUser, taskTitle } from './taskState';

const VISIBLE = 9;

interface TaskListProps {
  tasks: PersonalTask[];
  onOpen: (task: PersonalTask) => void;
  onDone: () => Promise<void>;
  onError: (exc: unknown) => void;
}

function ending(task: PersonalTask): string {
  if (task.outcome === 'dropped') return t('不用处理');
  return task.status === 'cancelled' ? t('已取消') : when(task.updated_at);
}

/** What waits for you, what is being done, and what is done. A task opens as its full conversation. */
export function TaskList({ tasks, onOpen, onDone, onError }: TaskListProps) {
  const [expanded, setExpanded] = useState(false);
  const [asking, setAsking] = useState<string>();
  const [stopping, setStopping] = useState<string>();
  const yours = tasks.filter(task => needsUser(task));
  const active = tasks.filter(task => !isTerminal(task) && !needsUser(task));
  const finished = tasks.filter(task => isTerminal(task) && !needsUser(task));
  if (!tasks.length) return <Blank title={t('暂无任务')} />;
  async function stop(task: PersonalTask) {
    setAsking(undefined); setStopping(task.id);
    try { await personalApi.cancel(task.id); await onDone(); } catch (exc) { onError(exc); } finally { setStopping(undefined); }
  }
  const row = (task: PersonalTask, props: Partial<Parameters<typeof Row>[0]>) => <div key={task.id} data-testid="personal-task" data-status={task.status}>
    <Row title={<span title={task.waiting_reason || task.progress || undefined}>{taskTitle(task)}</span>} onClick={() => onOpen(task)} {...props} />
  </div>;
  return <>
    {!!yours.length && <Section title={t('待处理')}>{yours.map(task => row(task, task.status === 'failed'
      ? { end: <span className="pa-error">{t('执行失败')}</span> } : { end: <i className="pa-dot" aria-label={t('待处理')} /> }))}</Section>}
    {!!active.length && <Section title={t('执行中')}>{active.map(task => asking === task.id
      ? <AskCard key={task.id} title={t('停止“{name}”？', { name: taskTitle(task) })} actions={<>
        <Button danger type="primary" onClick={() => void stop(task)}>{t('停止')}</Button><Button type="text" onClick={() => setAsking(undefined)}>{t('取消')}</Button></>} />
      : row(task, stopping === task.id ? { end: t('正在停止') } : {
        end: task.status === 'queued' ? t('排队') : undefined,
        actions: <Button size="small" onClick={() => setAsking(task.id)}>{t('停止')}</Button>,
      }))}</Section>}
    {!!finished.length && <Section title={t('已完成')}>
      {(expanded ? finished : finished.slice(0, VISIBLE)).map(task => row(task, { end: ending(task) }))}
      {finished.length > VISIBLE && <Row muted onClick={() => setExpanded(value => !value)} title={expanded ? t('收起') : t('更早的 {n} 个', { n: finished.length - VISIBLE })} />}
    </Section>}
  </>;
}
