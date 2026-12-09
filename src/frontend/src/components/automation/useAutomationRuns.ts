import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { getAutomationRuns, listRecentAutomationRuns } from '../../api';
import type { AutomationRun, AutomationTask } from '../../types';
import { isRunActive } from './automationUtils';

const RUNS_PER_TASK = 10;
const REFRESH_MS = 5_000;

type RunMap = Record<string, AutomationRun[]>;

/** Run `fetch` for each id, at most 6 at a time; one failing task does not affect the others. */
async function perTask(ids: string[], limit: number, alive: () => boolean): Promise<RunMap> {
  const queue = [...ids];
  const next: RunMap = {};
  await Promise.all(Array.from({ length: Math.min(6, queue.length) }, async () => {
    for (let id = queue.shift(); id && alive(); id = queue.shift()) next[id] = await getAutomationRuns(id, limit).catch(() => []);
  }));
  return next;
}

/**
 * Latest run of each task and, while the 记录 view is open, recent run history.
 * The task list carries `latest_run`, so the task view needs no extra request. Only tasks
 * with an active run are polled; when one finishes, `onSettled` refreshes the task list.
 */
export function useAutomationRuns(tasks: AutomationTask[], { history, onSettled }: { history: boolean; onSettled: () => void }) {
  // The latest run we know of per task: the list's `latest_run`, or a fresher polled one.
  // `updateTask` and older backends return tasks without the field; then keep what we had.
  const known = useRef<Record<string, { latest: AutomationRun | null; chat: AutomationRun | null }>>({});
  const [polled, setPolled] = useState<RunMap>({});
  const [historyRuns, setHistoryRuns] = useState<RunMap>({});
  const [historyLoading, setHistoryLoading] = useState(false);
  const generation = useRef(0);

  const latestByTask = useMemo(() => {
    const result: Record<string, { latest: AutomationRun | null; chat: AutomationRun | null } | undefined> = {};
    for (const task of tasks) {
      if (task.latest_run !== undefined) known.current[task.task_id] = { latest: task.latest_run, chat: task.latest_chat_run ?? null };
      result[task.task_id] = known.current[task.task_id];
    }
    return result;
  }, [tasks]);

  // Tasks from a backend without `latest_run` (e.g. an older local service): fetch them once.
  const legacyIds = useMemo(() => tasks.filter(task => !latestByTask[task.task_id]).map(task => task.task_id).join('|'), [tasks, latestByTask]);
  useEffect(() => {
    if (!legacyIds) return;
    let alive = true;
    void perTask(legacyIds.split('|'), RUNS_PER_TASK, () => alive).then(next => { if (alive) setPolled(prev => ({ ...prev, ...next })); });
    return () => { alive = false; };
  }, [legacyIds]);

  const latestOf = useCallback((task: AutomationTask): AutomationRun | undefined => {
    const fresh = polled[task.task_id]?.[0];
    const listed = latestByTask[task.task_id]?.latest ?? undefined;
    if (!fresh) return listed;
    if (!listed) return fresh;
    return (fresh.started_at || '') >= (listed.started_at || '') ? fresh : listed;
  }, [polled, latestByTask]);
  /** Newest run that has a conversation to open. */
  const chatRunOf = useCallback((task: AutomationTask): AutomationRun | undefined => {
    const latest = latestOf(task);
    if (latest?.chat_id) return latest;
    return polled[task.task_id]?.find(run => run.chat_id) ?? latestByTask[task.task_id]?.chat ?? undefined;
  }, [latestOf, polled, latestByTask]);

  const loadHistory = useCallback(async () => {
    const version = ++generation.current;
    setHistoryLoading(true);
    let grouped: RunMap = {};
    const recent = await listRecentAutomationRuns(RUNS_PER_TASK).catch(() => [] as AutomationRun[]);
    if (recent) for (const run of recent) (grouped[run.task_id] ||= []).push(run);
    else grouped = await perTask(tasks.map(task => task.task_id), RUNS_PER_TASK, () => version === generation.current);
    if (version !== generation.current) return;
    setHistoryRuns(grouped);
    setHistoryLoading(false);
  }, [tasks]);
  // History loads when the view opens; later task-list refreshes do not reload it.
  const loadHistoryRef = useRef(loadHistory);
  loadHistoryRef.current = loadHistory;
  useEffect(() => {
    if (!history) return;
    void loadHistoryRef.current();
    return () => { generation.current += 1; };
  }, [history]);

  const activeIds = useMemo(() => tasks.filter(task => {
    const latest = latestOf(task);
    return (latest && isRunActive(latest)) || (history && historyRuns[task.task_id]?.some(isRunActive));
  }).map(task => task.task_id).join('|'), [tasks, latestOf, history, historyRuns]);
  const settled = useRef(onSettled);
  settled.current = onSettled;
  useEffect(() => {
    if (!activeIds) return;
    const ids = activeIds.split('|');
    let alive = true;
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      void perTask(ids, history ? RUNS_PER_TASK : 1, () => alive).then(next => {
        if (!alive) return;
        setPolled(prev => ({ ...prev, ...next }));
        if (history) setHistoryRuns(prev => ({ ...prev, ...next }));
        // A run finished: next_run_at, run_count and status may have changed.
        if (ids.some(id => next[id]?.length && !next[id].some(isRunActive))) settled.current();
      });
    }, REFRESH_MS);
    return () => { alive = false; window.clearInterval(timer); };
  }, [activeIds, history]);

  const reload = useCallback(() => {
    setPolled({});
    if (history) void loadHistory();
  }, [history, loadHistory]);

  const runs = useMemo(() => {
    if (!history) return {};
    const merged: RunMap = { ...historyRuns };
    // The newest run from the list may be newer than the loaded history.
    for (const task of tasks) {
      const latest = latestOf(task);
      const list = merged[task.task_id] || [];
      if (latest && !list.some(run => run.run_id === latest.run_id)) merged[task.task_id] = [latest, ...list];
      else if (latest) merged[task.task_id] = list.map(run => run.run_id === latest.run_id ? latest : run);
    }
    return merged;
  }, [history, historyRuns, tasks, latestOf]);

  return { latestOf, chatRunOf, runs, loading: historyLoading, reload };
}
