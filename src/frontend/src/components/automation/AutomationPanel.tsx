import { useEffect, useState } from 'react';
import { Button, Dropdown, Segmented } from 'antd';
import { ArrowUpDown, Check, ChevronRight, RefreshCw } from 'lucide-react';
import { usePanelHeader } from '../../hooks/usePageConfig';
import { t } from '../../i18n';
import { navigateTo, pathForPanel } from '../../routing/navigation';
import { useRouteSubs } from '../../routing/usePanel';
import { useAutomationStore } from '../../stores/automationStore';
import { unreadResult, useTaskNotificationStore } from '../../stores/taskNotificationStore';
import '../../styles/automation.css';
import type { AutomationRun, AutomationTask } from '../../types';
import { SkeletonLines } from '../common/LoadState';
import { Blank, IconButton, List, Page, SearchAction, Section } from '../ui';
import { AutomationCreateModal } from './AutomationCreateModal';
import { AutomationPresetCarousel } from './AutomationPresetCarousel';
import type { AutomationPreset } from './automationPresets';
import { AutomationRunList } from './AutomationRunList';
import { AutomationTaskPage } from './AutomationTaskPage';
import { AutomationTaskRow } from './AutomationTaskRow';
import { openTaskRun } from './taskActions';
import { useTaskRailStore } from './taskRailStore';
import { useAutomationRuns } from './useAutomationRuns';

type SortKey = 'attention' | 'created_desc' | 'created_asc' | 'next_run';
const SORTS: Array<[SortKey, string]> = [['attention', t('待处理优先')], ['created_desc', t('按创建时间倒序')], ['created_asc', t('按创建时间正序')], ['next_run', t('按下次执行时间')]];
const compare: Record<SortKey, (a: AutomationTask, b: AutomationTask) => number> = {
  attention: (a, b) => (b.created_at || '').localeCompare(a.created_at || ''),
  created_desc: (a, b) => (b.created_at || '').localeCompare(a.created_at || ''),
  created_asc: (a, b) => (a.created_at || '').localeCompare(b.created_at || ''),
  // 没有下次执行时间的（手动、已停用）排在最后
  next_run: (a, b) => (a.next_run_at || '9').localeCompare(b.next_run_at || '9'),
};

export function AutomationPanel() {
  // 任务有自己的地址（/automation/<任务id>），可以直接分享
  const taskId = useRouteSubs()[0];
  return taskId ? <AutomationTaskPage key={taskId} taskId={taskId} /> : <AutomationHome />;
}

function AutomationHome() {
  const { tasks, loading, availabilityWarning, fetchTasks } = useAutomationStore();
  const { title } = usePanelHeader('automation', { title: t('全部任务') });
  const notices = useTaskNotificationStore(s => s.notices);
  const [view, setView] = useState<'tasks' | 'runs'>('tasks');
  const { latestOf, chatRunOf, runs, loading: runsLoading, reload } = useAutomationRuns(tasks, { history: view === 'runs', onSettled: fetchTasks });
  // false 关闭；null 空白新建；带示例时预填
  const [creating, setCreating] = useState<AutomationPreset | null | false>(false);
  const [keyword, setKeyword] = useState('');
  const [sort, setSort] = useState<SortKey>('attention');
  const [showEnded, setShowEnded] = useState(false);
  useEffect(() => { void fetchTasks(); }, [fetchTasks]);

  const isUnread = (run?: AutomationRun) => !!run?.chat_id && unreadResult(notices['chat:' + run.chat_id]);
  const word = keyword.trim().toLowerCase();
  const shown = tasks.filter(task => !word || [task.name, task.description, task.prompt].some(text => text?.toLowerCase().includes(word))).sort(compare[sort]);
  const refresh = () => { void fetchTasks(); void reload(); };
  const open = (task: AutomationTask) => {
    const latest = chatRunOf(task);
    useTaskRailStore.getState().show(latest ? 'history' : 'settings');
    if (latest) openTaskRun(task, latest); else navigateTo(pathForPanel('automation', task.task_id));
  };
  const rows = (items: AutomationTask[]) => <List stack boxed className="jx-taskList">{items.map(task => {
    const latest = latestOf(task);
    return <AutomationTaskRow key={task.task_id} task={task} latest={latest} unread={isUnread(latest)} onOpen={() => open(task)} onChanged={refresh}
      onSettings={() => { useTaskRailStore.getState().show('settings'); if (latest?.chat_id) openTaskRun(task, latest); else navigateTo(pathForPanel('automation', task.task_id)); }} />;
  })}</List>;

  const groupOf = (task: AutomationTask) => {
    const latest = latestOf(task);
    if (task.status === 'disabled') return 'attention';
    if (task.status === 'paused') return 'paused';
    if (task.status !== 'active') return 'ended';
    return latest?.status === 'failed' ? 'attention' : isUnread(latest) ? 'fresh' : 'other';
  };
  const groups: Record<string, AutomationTask[]> = { attention: [], fresh: [], other: [], paused: [], ended: [] };
  for (const task of shown) groups[groupOf(task)].push(task);
  const grouped = groups.attention.length + groups.fresh.length + groups.paused.length > 0;

  const list = sort !== 'attention' ? rows(shown) : <div className="jx-taskGroups">
    {groups.attention.length > 0 && <Section title={t('待处理')}>{rows(groups.attention)}</Section>}
    {groups.fresh.length > 0 && <Section title={t('有新结果')}>{rows(groups.fresh)}</Section>}
    {groups.other.length > 0 && <Section title={grouped ? t('其他') : undefined}>{rows(groups.other)}</Section>}
    {groups.paused.length > 0 && <Section title={t('已暂停')}>{rows(groups.paused)}</Section>}
    {groups.ended.length > 0 && <div><Button type="text" size="small" className={`jx-taskGroups-ended${showEnded ? ' is-open' : ''}`} aria-expanded={showEnded}
      onClick={() => setShowEnded(value => !value)}>{t('已结束（{n}）', { n: groups.ended.length })}<ChevronRight /></Button>
      {showEnded && rows(groups.ended)}</div>}
  </div>;

  return <Page title={title} className="jx-taskPage" actions={<>
    <SearchAction value={keyword} onChange={setKeyword} placeholder={t('搜索定时任务')} />
    {view === 'tasks' ? <Dropdown trigger={['click']} menu={{ items: SORTS.map(([key, label]) =>
      ({ key, label, extra: key === sort ? <Check /> : undefined, onClick: () => setSort(key) })) }}>
      <IconButton label={t('排序')} icon={<ArrowUpDown />} />
    </Dropdown> : <IconButton label={t('刷新')} icon={<RefreshCw />} loading={runsLoading} onClick={refresh} />}
    <Segmented aria-label={t('定时任务视图')} value={view} onChange={setView} options={[{ value: 'tasks', label: t('任务') }, { value: 'runs', label: t('记录') }]} />
    <Button type="primary" onClick={() => setCreating(null)}>{t('新建任务')}</Button>
  </>}>
    {view === 'tasks' && !word && <AutomationPresetCarousel onPick={setCreating} />}
    {availabilityWarning && <Blank error title={t(availabilityWarning)} action={<Button onClick={refresh}>{t('重新连接')}</Button>} />}
    {loading && !tasks.length ? <SkeletonLines rows={5} />
      : !shown.length ? word ? <Blank title={t('未找到“{name}”', { name: keyword.trim() })} action={<Button onClick={() => setKeyword('')}>{t('清除搜索')}</Button>} />
        : !availabilityWarning && <Blank title={t('暂无定时任务')} action={<Button onClick={() => setCreating(null)}>{t('新建任务')}</Button>} />
      : view === 'tasks' ? list : <AutomationRunList tasks={shown} runs={runs} isUnread={isUnread} onOpen={openTaskRun} onOpenTask={open} />}
    <AutomationCreateModal open={creating !== false} preset={creating || null} onClose={() => setCreating(false)} onCreated={() => { setCreating(false); void fetchTasks(); }} />
  </Page>;
}
