import { useCallback, useEffect, useRef, useState } from 'react';
import { automationAvailabilityWarning, getAutomationRuns, listAutomations } from '../../api';
import { useAuthStore } from '../../stores/authStore';
import type { AutomationRun, AutomationTask, ProjectDetail } from '../../types';
import { t } from '../../i18n';

const FOCUS_REFRESH_MS = 30_000;

export interface ProjectAutomation { task: AutomationTask; latest?: AutomationRun; error?: string }

/** 项目里的定时任务和各自最近一次结果。 */
export function useProjectAutomations(project: ProjectDetail) {
  const userId = useAuthStore(s => s.authUser?.user_id);
  const generation = useRef(0);
  const [entries, setEntries] = useState<ProjectAutomation[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const loadedAt = useRef(0);
  const reload = useCallback(async () => {
    const version = ++generation.current;
    loadedAt.current = Date.now();
    setLoading(true);
    setError('');
    try {
      // The server filters by project and returns each task's latest run in the same response.
      const tasks = (await listAutomations({ projectId: project.project_id }))
        // An older backend ignores project_id, so keep checking it here.
        .filter(task => task.project_id === project.project_id && (task.execution_location === 'local') === (project.kind === 'local'));
      const results: ProjectAutomation[] = tasks.map(task => ({ task, latest: task.latest_run ?? undefined }));
      // An older backend does not send latest_run: ask per task, at most 4 at a time.
      const legacy = results.filter(entry => entry.task.latest_run === undefined);
      await Promise.all(Array.from({ length: Math.min(4, legacy.length) }, async () => {
        for (let entry = legacy.shift(); entry && version === generation.current; entry = legacy.shift()) {
          try { entry.latest = (await getAutomationRuns(entry.task.task_id, 1))[0]; }
          catch (failure) { entry.error = failure instanceof Error ? failure.message : t('加载失败'); }
        }
      }));
      if (version !== generation.current) return;
      setEntries(results);
      setError(automationAvailabilityWarning());
    } catch (failure) {
      if (version === generation.current) setError(failure instanceof Error ? failure.message : t('加载失败'));
    } finally {
      if (version === generation.current) setLoading(false);
    }
  }, [project.project_id, project.kind]);
  useEffect(() => {
    void reload();
    // Coming back to the window refreshes at most every 30 s, not on every alt-tab.
    const onFocus = () => { if (!document.hidden && Date.now() - loadedAt.current > FOCUS_REFRESH_MS) void reload(); };
    window.addEventListener('focus', onFocus);
    return () => { generation.current += 1; window.removeEventListener('focus', onFocus); };
  }, [reload, userId]);
  return { entries, loading, error, reload };
}
