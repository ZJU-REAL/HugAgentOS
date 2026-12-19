import { type ReactNode, useState } from 'react';
import { Button, message } from 'antd';
import { X, Plus, Trash2, Download } from 'lucide-react';
import { IconButton, confirmDanger, Row, Section, AskCard, Blank, FileGlyph } from '../ui';
import { t } from '../../i18n';
import { SkeletonLines } from '../common/LoadState';
import { ChannelList } from './channels/ChannelList';
import { PersonalComputers } from './computer/PersonalComputers';
import { DeviceSessionList } from './computer/DeviceSessions';
import type { DeviceSessionsState } from './computer/useDeviceSessions';
import { personalApi, type PersonalSchedule, errorText, type OutputPage, type PersonalOutput, type ChannelType, type PersonalConversation, type PersonalDevice, type PersonalMonitor, type PersonalTask } from './api';
import { when } from './shared/when';
import { ScheduleEditor } from './scheduling/ScheduleEditor';
import { isTerminal, needsUser, taskTitle } from './tasks/taskState';
import { fileTabId, useCanvasStore, type CanvasArtifact } from '../../stores/canvasStore';
import { formatDateKey } from '../../utils/date';
import { WEEK } from '../../constants/units';

export type SideTab = 'tasks' | 'files' | 'schedules' | 'computers' | 'channels';
const TABS: { key: SideTab; label: string }[] = [
  { key: 'tasks', label: '任务' }, { key: 'files', label: '文件' }, { key: 'schedules', label: '定时' }, { key: 'computers', label: '电脑' }, { key: 'channels', label: '频道' },
];

/** The side panel's tabs: in the frame's top bar beside the conversation, or inside the panel when it lies over it. */
export function SideTabs({ value, attention, onChange }: { value: SideTab; attention: boolean; onChange: (tab: SideTab) => void }) {
  return <div className="pa-tabs" role="tablist" aria-label={t('Personal Agent 状态')}>{TABS.map(tab => <Button key={tab.key} type="text" size="small" role="tab" aria-selected={tab.key === value}
    className={tab.key === value ? 'is-on' : ''} onClick={() => onChange(tab.key)}>{t(tab.label)}{tab.key === 'tasks' && attention && tab.key !== value && <i className="pa-dot" aria-label={t('待处理')} />}</Button>)}</div>;
}

interface PersonalSideProps {
  tab: SideTab;
  onTab: (tab: SideTab) => void;
  attention: boolean;
  /** The panel lies over the conversation: it carries its own tabs and a close button. */
  floating: boolean;
  onClose: () => void;
  monitor?: PersonalMonitor;
  name: string;
  conversations: PersonalConversation[];
  selectedChatId?: string;
  onSelectChat: (id?: string) => void;
  binding?: ChannelType;
  onBinding: (type?: ChannelType) => void;
  pairing: boolean;
  onPairing: (open: boolean) => void;
  device?: PersonalDevice;
  onDevice: (device?: PersonalDevice) => void;
  sessions: DeviceSessionsState;
  onOpenTask: (task: PersonalTask) => void;
  onNewSchedule: () => void;
  onRefresh: () => Promise<void>;
  onError: (exc: unknown) => void;
}

/** What the agent is doing and what it works with, one subject at a time. */
export function PersonalSide({ tab, onTab, attention, floating, onClose, monitor, name, conversations, selectedChatId, onSelectChat, binding, onBinding, pairing, onPairing, device, onDevice, sessions, onOpenTask, onNewSchedule, onRefresh, onError }: PersonalSideProps) {
  const working = monitor?.tasks.find(task => task.status === 'running');
  const views: Record<SideTab, ReactNode> = {
    tasks: monitor && <TaskList tasks={monitor.tasks} onOpen={onOpenTask} onDone={onRefresh} onError={onError} />,
    files: monitor && <OutputList page={monitor.outputs} />,
    schedules: monitor && <ScheduleList items={monitor.schedules || []} onNew={onNewSchedule} onDone={onRefresh} onError={onError} />,
    computers: device ? <DeviceSessionList name={device.name} sessions={sessions} onBack={() => onDevice(undefined)} />
      : <PersonalComputers agentName={name} devices={monitor?.devices || []} devicesLoaded={!!monitor} status={monitor?.agent?.computer_status} activity={working?.progress || undefined}
        pairing={pairing} onPairing={onPairing} onSessions={onDevice} onChange={onRefresh} />,
    channels: <ChannelList agentName={name} conversations={conversations} selectedChatId={selectedChatId} onSelectChat={onSelectChat} binding={binding} onBinding={onBinding} />,
  };
  return <aside className={'pa-side' + (floating ? ' pa-side--floating' : '')} aria-label={t('Personal Agent 状态')}>
    {floating && <header className="pa-side-top"><SideTabs value={tab} attention={attention} onChange={onTab} /><IconButton label={t('关闭')} icon={<X />} onClick={onClose} /></header>}
    <div className="pa-side-body" data-monitor-section={tab}>{views[tab] || <SkeletonLines rows={6} />}</div>
  </aside>;
}

interface ScheduleListProps {
  items: PersonalSchedule[];
  /** New schedules are made by telling the agent, so this starts the sentence in the composer. */
  onNew: () => void;
  onDone: () => Promise<void>;
  onError: (exc: unknown) => void;
}

/** What comes next, then what has stopped. A schedule is edited where the list was. */
function ScheduleList({ items, onNew, onDone, onError }: ScheduleListProps) {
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

function artifact(file: PersonalOutput): CanvasArtifact {
  return { file_id: file.id, name: file.name.split(/[\\/]/).pop() || file.name, url: file.url, mime_type: file.mime_type, size: file.size_bytes, origin: 'cloud' };
}

/** Files the agent made, newest first; a file opens in the canvas beside the conversation. */
function OutputList({ page }: { page?: OutputPage }) {
  const [older, setOlder] = useState<PersonalOutput[]>([]);
  const [busy, setBusy] = useState(false);
  const activeTabId = useCanvasStore(s => (s.isOpen ? s.activeTabId : null));
  const openCanvas = useCanvasStore(s => s.openCanvas);
  const newest = page?.items || [];
  const items = [...newest, ...older.filter(item => !newest.some(file => file.id === item.id))];
  if (!items.length) return <Blank title={t('暂无文件')} />;
  async function more() {
    setBusy(true);
    try { const next = await personalApi.outputs(items[items.length - 1].id); setOlder(list => [...list, ...next.items]); }
    catch (exc) { message.error(errorText(exc)); } finally { setBusy(false); }
  }
  const now = Date.now();
  const today = formatDateKey(now);
  const group = (file: PersonalOutput) => formatDateKey(file.created_at) === today ? 0 : now - Date.parse(file.created_at) < WEEK ? 1 : 2;
  const left = (page?.total || 0) - items.length;
  return <>{[t('今天'), t('最近 7 天'), t('更早')].map((title, index) => {
    const files = items.filter(file => group(file) === index);
    return files.length > 0 && <Section key={title} title={title}>{files.map(file => {
      const target = artifact(file);
      return <Row key={file.id} icon={<FileGlyph name={target.name} />} title={target.name} selected={activeTabId === fileTabId(target)} onClick={() => openCanvas(target)} end={index ? when(file.created_at) : undefined}
        actions={<IconButton label={t('下载 {name}', { name: target.name })} icon={<Download />} href={file.url} download={target.name} />} />;
    })}</Section>;
  })}
  {left > 0 && <Row muted onClick={() => void more()} title={busy ? t('正在加载…') : t('加载更多（{n}）', { n: left })} />}</>;
}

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
function TaskList({ tasks, onOpen, onDone, onError }: TaskListProps) {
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
