import { useEffect, useState, useCallback, useRef } from 'react';
import { Button, Dropdown, Segmented } from 'antd';
import { ArrowUpDown, Check, ChevronRight, RefreshCw, ChevronLeft, Clock, LoaderCircle } from 'lucide-react';
import { usePanelHeader } from '../../hooks/usePageConfig';
import { t } from '../../i18n';
import { navigateTo, pathForPanel } from '../../routing/navigation';
import { useRouteSubs } from '../../routing/usePanel';
import { useAutomationStore } from '../../stores/automationStore';
import { unreadResult, useTaskNotificationStore } from '../../stores/taskNotificationStore';
import '../../styles/automation.css';
import type { AutomationRun, AutomationTask } from '../../types';
import { SkeletonLines } from '../common/LoadState';
import { Blank, IconButton, List, Page, SearchAction, Section, Row } from '../ui';
import { AutomationCreateModal } from './AutomationCreateModal';
import { cronToHumanReadable, formatRunClock, isRunActive } from './automationUtils';
import { AUTOMATION_PRESETS } from '../../constants/automation';
import type { AutomationPreset } from './automationPresets';
import { useNow } from '../../hooks/useNow';
import { formatDateKey, formatHourMinute } from '../../utils/date';
import { formatDayLabel } from '../../utils/listTime';
import { stripMarkdown } from '../../utils/markdown';
import { taskName, canRun, triggerTask, openTaskRun } from './taskActions';
import AutomationTaskRail from './AutomationTaskRail';
import { useAutomationTask } from './useAutomationTask';
import { AutomationTaskRow } from './AutomationTaskRow';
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
        : !availabilityWarning && <Blank icon={<Clock />} title={t('暂无定时任务')} action={<Button onClick={() => setCreating(null)}>{t('新建任务')}</Button>} />
      : view === 'tasks' ? list : <AutomationRunList tasks={shown} runs={runs} isUnread={isUnread} onOpen={openTaskRun} onOpenTask={open} />}
    <AutomationCreateModal open={creating !== false} preset={creating || null} onClose={() => setCreating(false)} onCreated={() => { setCreating(false); void fetchTasks(); }} />
  </Page>;
}

const DISPLAY_LIMIT = 50;

interface Props {
  tasks: AutomationTask[];
  runs: Record<string, AutomationRun[]>;
  isUnread: (run: AutomationRun) => boolean;
  onOpen: (task: AutomationTask, run: AutomationRun) => void;
  onOpenTask: (task: AutomationTask) => void;
}

/** 所有任务的执行记录，按天分组；今天还没执行的排在最前。 */
function AutomationRunList({ tasks, runs, isUnread, onOpen, onOpenTask }: Props) {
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

function AutomationTaskPage({ taskId }: { taskId: string }) {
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

function AutomationPresetCarousel({ onPick }: { onPick: (preset: AutomationPreset) => void }) {
  const trackRef = useRef<HTMLDivElement | null>(null);
  const frameRef = useRef<number | null>(null);
  const [edges, setEdges] = useState({ atStart: true, atEnd: false });

  // 平滑滚动时 scroll 事件按帧连发，合并到一帧里量一次，翻到头才更新箭头
  const syncEdges = useCallback(() => {
    if (frameRef.current !== null) return;
    frameRef.current = window.requestAnimationFrame(() => {
      frameRef.current = null;
      const el = trackRef.current;
      if (!el) return;
      const next = { atStart: el.scrollLeft <= 1, atEnd: el.scrollLeft + el.clientWidth >= el.scrollWidth - 1 };
      setEdges(prev => prev.atStart === next.atStart && prev.atEnd === next.atEnd ? prev : next);
    });
  }, []);
  useEffect(() => {
    syncEdges();
    window.addEventListener('resize', syncEdges);
    return () => {
      window.removeEventListener('resize', syncEdges);
      if (frameRef.current !== null) window.cancelAnimationFrame(frameRef.current);
    };
  }, [syncEdges]);
  const page = (dir: -1 | 1) => {
    const el = trackRef.current;
    if (el) el.scrollBy({ left: dir * Math.max(el.clientWidth - 80, 240), behavior: 'smooth' });
  };

  return <section className="jx-taskPresets" aria-label={t('推荐任务')}>
    <div className="jx-taskPresets-head">
      <div className="jx-taskPresets-title">{t('推荐任务')}</div>
      <div className="jx-taskPresets-nav">
        <button type="button" className="jx-taskPresets-arrow" aria-label={t('上一组')} disabled={edges.atStart} onClick={() => page(-1)}><ChevronLeft /></button>
        <button type="button" className="jx-taskPresets-arrow" aria-label={t('下一组')} disabled={edges.atEnd} onClick={() => page(1)}><ChevronRight /></button>
      </div>
    </div>
    <div className="jx-taskPresets-track" ref={trackRef} onScroll={syncEdges} data-at-end={edges.atEnd ? 'true' : 'false'}>
      {AUTOMATION_PRESETS.map(preset => <button type="button" key={preset.id} className="jx-taskPresets-card" onClick={() => onPick(preset)}>
        <span className="jx-taskPresets-cardTitle">{preset.title}</span>
        <span className="jx-taskPresets-cardDesc">{preset.prompt}</span>
        <span className="jx-taskPresets-cardCron"><Clock />{cronToHumanReadable(preset.cron)}</span>
      </button>)}
    </div>
  </section>;
}
