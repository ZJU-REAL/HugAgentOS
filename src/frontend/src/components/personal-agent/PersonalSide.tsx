import type { ReactNode } from 'react';
import { Button } from 'antd';
import { X } from 'lucide-react';
import { IconButton } from '../ui';
import { t } from '../../i18n';
import { SkeletonLines } from '../common/LoadState';
import { ChannelList } from './channels/ChannelList';
import { PersonalComputers } from './computer/PersonalComputers';
import { DeviceSessionList } from './computer/DeviceSessions';
import type { DeviceSessionsState } from './computer/useDeviceSessions';
import { ScheduleList } from './scheduling/ScheduleList';
import { TaskList } from './tasks/TaskList';
import { OutputList } from './workspace/OutputList';
import { type ChannelType, type PersonalConversation, type PersonalDevice, type PersonalMonitor, type PersonalTask } from './api';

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
