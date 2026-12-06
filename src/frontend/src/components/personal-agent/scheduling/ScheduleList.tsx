import { useState } from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { confirmDanger, IconButton, Row, Section } from '../../ui';
import { personalApi, type PersonalSchedule } from '../api';
import { when } from '../shared/when';
import { t } from '../../../i18n';
import { ScheduleEditor } from './ScheduleEditor';

interface ScheduleListProps {
  items: PersonalSchedule[];
  /** New schedules are made by telling the agent, so this starts the sentence in the composer. */
  onNew: () => void;
  onDone: () => Promise<void>;
  onError: (exc: unknown) => void;
}

/** What comes next, then what has stopped. A schedule is edited where the list was. */
export function ScheduleList({ items, onNew, onDone, onError }: ScheduleListProps) {
  const [editing, setEditing] = useState<string>();
  const item = items.find(schedule => schedule.id === editing);
  if (item) return <ScheduleEditor key={item.id} item={item} onClose={() => setEditing(undefined)} onSaved={onDone} />;
  const ahead = items.filter(schedule => schedule.enabled !== false && schedule.next_run);
  const remove = (schedule: PersonalSchedule) => confirmDanger({ title: t('删除“{name}”？', { name: schedule.title }), content: t('已生成的结果将保留。'),
    onOk: async () => { try { await personalApi.deleteSchedule(schedule.id); await onDone(); } catch (exc) { onError(exc); } } });
  const row = (schedule: PersonalSchedule, end: string) => <div key={schedule.id} data-testid="pa-schedule"><Row title={<span title={schedule.instruction}>{schedule.title}</span>} end={end} onClick={() => setEditing(schedule.id)}
    actions={<IconButton label={t('删除定时任务')} icon={<Trash2 />} onClick={() => remove(schedule)} />} /></div>;
  const stopped = items.filter(schedule => !ahead.includes(schedule));
  return <>
    {!!ahead.length && <Section title={t('即将执行')}>{ahead.map(schedule => row(schedule, when(schedule.next_run, true)))}</Section>}
    {!!stopped.length && <Section title={t('已停止')}>{stopped.map(schedule => row(schedule, schedule.enabled === false ? t('已暂停') : t('已结束')))}</Section>}
    <Row icon={<Plus />} title={t('新建')} onClick={onNew} />
  </>;
}
