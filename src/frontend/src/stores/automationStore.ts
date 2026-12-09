import { create } from 'zustand';
import {
  automationAvailabilityWarning,
  deleteAutomation as deleteAutomationApi,
  isHybridDual,
  listAutomations,
  listLocalAutomations,
  pauseAutomation as pauseApi,
  resumeAutomation as resumeApi,
  triggerAutomation as triggerApi,
  updateAutomation as updateApi,
  type UpdateAutomationRequest,
} from '../api';
import { navigateTo, pathForPanel } from '../routing/navigation';
import type { AutomationTask } from '../types';

interface AutomationState {
  tasks: AutomationTask[];
  loading: boolean;
  availabilityWarning: string;

  setSelectedTaskId: (id: string | null) => void;

  /** `background` marks timer polls so they never count as user activity. */
  fetchTasks: (options?: { background?: boolean }) => Promise<void>;
  /** Dual mode: refresh only this device's tasks, keeping the cloud ones (local plane came up). */
  refreshLocalTasks: () => Promise<void>;
  removeTask: (taskId: string) => Promise<void>;
  togglePause: (task: AutomationTask) => Promise<void>;
  triggerNow: (taskId: string) => Promise<void>;
  updateTask: (taskId: string, data: UpdateAutomationRequest) => Promise<AutomationTask>;
  reset: () => void;
}

let taskRequestVersion = 0;
/** A full list (both sides) has landed since the last reset; a local-only merge needs one. */
let fullListLoaded = false;

export const useAutomationStore = create<AutomationState>((set, get) => ({
  tasks: [],
  loading: false,
  availabilityWarning: '',

  // 打开 / 关闭任务详情 = 换地址（/automation/<任务id>），不在 store 里另存一份位置
  setSelectedTaskId: (id) => navigateTo(pathForPanel('automation', id)),

  fetchTasks: async (options) => {
    const version = ++taskRequestVersion;
    set({ loading: true });
    try {
      const tasks = await listAutomations({ background: options?.background });
      if (version !== taskRequestVersion) return;
      fullListLoaded = true;
      set({ tasks, availabilityWarning: automationAvailabilityWarning() });
    } catch (e) {
      if (version !== taskRequestVersion) return;
      set({ availabilityWarning: e instanceof Error ? e.message : '任务列表暂不可用' });
      console.error('Failed to fetch automations:', e);
    } finally {
      if (version === taskRequestVersion) set({ loading: false });
    }
  },

  refreshLocalTasks: async () => {
    if (!isHybridDual() || !fullListLoaded) return get().fetchTasks({ background: true });
    const version = ++taskRequestVersion;
    try {
      const local = await listLocalAutomations({ background: true });
      if (version !== taskRequestVersion) return;
      const cloud = get().tasks.filter((task) => !task.task_id.startsWith('local:'));
      const tasks = [...cloud, ...local].sort((a, b) => (b.created_at || '').localeCompare(a.created_at || ''));
      set({ tasks, availabilityWarning: automationAvailabilityWarning() });
    } catch (e) {
      if (version !== taskRequestVersion) return;
      set({ availabilityWarning: automationAvailabilityWarning() });
      console.error('Failed to refresh local automations:', e);
    } finally {
      // A superseded full fetch left `loading` set; this request now owns the version.
      if (version === taskRequestVersion) set({ loading: false });
    }
  },

  removeTask: async (taskId) => {
    try {
      await deleteAutomationApi(taskId);
      set((s) => ({ tasks: s.tasks.filter((t) => t.task_id !== taskId) }));
    } catch (e) {
      console.error('Failed to delete automation:', e);
      throw e;
    }
  },

  togglePause: async (task) => {
    try {
      if (task.status === 'active') {
        await pauseApi(task.task_id);
      } else if (task.status === 'paused' || task.status === 'disabled') {
        await resumeApi(task.task_id);
      }
      await get().fetchTasks();
    } catch (e) {
      console.error('Failed to toggle automation:', e);
      throw e;
    }
  },

  triggerNow: async (taskId) => {
    try {
      await triggerApi(taskId);
    } catch (e) {
      console.error('Failed to trigger automation:', e);
      throw e;
    }
  },

  updateTask: async (taskId, data) => {
    const updated = await updateApi(taskId, data);
    set((s) => ({ tasks: s.tasks.map((t) => (t.task_id === taskId ? updated : t)) }));
    return updated;
  },

  reset: () => { taskRequestVersion += 1; fullListLoaded = false; set({ tasks: [], availabilityWarning: '', loading: false }); },
}));
