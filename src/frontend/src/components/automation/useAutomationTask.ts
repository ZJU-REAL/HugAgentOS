import { useCallback, useEffect, useRef, useState } from 'react';
import { getAutomation, getAutomationRuns } from '../../api';
import { t } from '../../i18n';
import type { AutomationRun, AutomationTask } from '../../types';
import { isRunActive } from './automationUtils';

/** 一个任务和它的执行记录；执行中自动刷新。 */
export function useAutomationTask(taskId: string) {
  const [task, setTask] = useState<AutomationTask | null>(null);
  const [runs, setRuns] = useState<AutomationRun[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const generation = useRef(0);
  const reload = useCallback(async () => {
    const version = ++generation.current;
    try {
      const [nextTask, nextRuns] = await Promise.all([getAutomation(taskId), getAutomationRuns(taskId, 50)]);
      if (version !== generation.current) return;
      setTask(nextTask);
      setRuns(nextRuns);
      setError('');
    } catch (failure) { if (version === generation.current) setError((failure as Error)?.message || t('加载失败')); }
    finally { if (version === generation.current) setLoading(false); }
  }, [taskId]);
  useEffect(() => { void reload(); return () => { generation.current += 1; }; }, [reload]);
  const running = runs.some(isRunActive);
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => { if (!document.hidden) void reload(); }, 5_000);
    return () => window.clearInterval(timer);
  }, [running, reload]);
  return { task, setTask, runs, loading, error, reload };
}
