import { useEffect } from 'react';
import { listSessions } from '../api';
import { useAuthStore } from '../stores/authStore';
import { useAutomationStore } from '../stores/automationStore';
import { automationRunsLive } from '../components/automation/automationUtils';
import type { AutomationTask } from '../types';
import { useChatStore } from '../stores/chatStore';
import { conversationTitle } from '../utils/conversationTitle';
import { isAutomationHistoryChat } from '../utils/history';

/** A run is live or due soon: new conversations can appear at any moment. */
const BUSY_POLL_MS = 15_000;
/** Nothing is running or due: the task list poll (60 s here) still notices a run starting. */
const IDLE_POLL_MS = 60_000;

/** What changes when the scheduler starts a run (a new conversation may come with it). */
function runSignature(tasks: AutomationTask[]): string {
  return tasks.map(task => `${task.task_id}:${task.run_count}:${task.last_run_at ?? ''}:${task.latest_run?.run_id ?? ''}:${task.latest_run?.status ?? ''}`).join('|');
}

/** Discover sessions created by the scheduler while this module is open.
 * `localReadyGeneration` changes once per local-plane rising edge (localReadyHub).
 * Every 15 s while a run is live or due, every 60 s otherwise, and at once when the task
 * list shows a run started or finished; hidden pages make no requests. */
export function useAutomationConversations(userId: string, enabled: boolean, localReadyGeneration: number) {
  useEffect(() => {
    if (!userId || !enabled) return;
    let cancelled = false;
    let fetching = false;
    let timer: number | undefined;
    const schedule = () => {
      window.clearTimeout(timer);
      if (cancelled || document.hidden) { timer = undefined; return; }
      const delay = automationRunsLive(useAutomationStore.getState().tasks) ? BUSY_POLL_MS : IDLE_POLL_MS;
      timer = window.setTimeout(() => { void refresh().finally(schedule); }, delay);
    };
    const refresh = async () => {
      if (fetching || document.hidden) return;
      fetching = true;
      const known = new Set(Object.keys(useChatStore.getState().store.chats));
      try {
        const { items } = await listSessions(1, 100, { background: true });
        if (cancelled || useAuthStore.getState().authUser?.user_id !== userId) return;
        const chat = useChatStore.getState();
        const sessions = items.filter(isAutomationHistoryChat)
          // A deletion completed during the request must not be undone by its stale response.
          .filter(item => !known.has(item.id) || !!chat.store.chats[item.id]);
        chat.updateStore(prev => {
          const chats = { ...prev.chats };
          const order = [...prev.order];
          for (const session of sessions) {
            const prior = chats[session.id];
            chats[session.id] = prior ? {
              ...session, ...prior,
              title: conversationTitle(prior.title),
              updatedAt: Math.max(session.updatedAt, prior.updatedAt),
              automationTaskId: session.automationTaskId,
              automationRun: session.automationRun,
            } : session;
            if (!order.includes(session.id)) order.push(session.id);
          }
          return { chats, order };
        });
        sessions.forEach(session => chat.addBackendSessionId(session.id));
      } catch (error) {
        if (!cancelled) console.warn('Task conversation refresh failed', error);
      } finally {
        fetching = false;
      }
    };
    void refresh().finally(schedule);
    const visible = () => { void refresh(); schedule(); };
    document.addEventListener('visibilitychange', visible);
    // A run started or finished (seen by the task list poll): look now, then pick the pace again.
    let signature = runSignature(useAutomationStore.getState().tasks);
    let live = automationRunsLive(useAutomationStore.getState().tasks);
    const unsubscribe = useAutomationStore.subscribe(state => {
      const next = runSignature(state.tasks);
      const nextLive = automationRunsLive(state.tasks);
      if (next === signature && nextLive === live) return;
      // The first list landing after mount is not a run starting.
      const changed = next !== signature && signature !== '';
      signature = next; live = nextLive;
      if (changed) void refresh();
      schedule();
    });
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      unsubscribe();
      document.removeEventListener('visibilitychange', visible);
    };
  }, [userId, enabled, localReadyGeneration]);
}
