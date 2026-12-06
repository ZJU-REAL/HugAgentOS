import { useCallback } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { useChatStore, useUIStore } from '../../stores';
import { latestDayUnread, taskIndicator, useTaskNotificationStore, type TaskNotice } from '../../stores/taskNotificationStore';

export type ChatStatus = ReturnType<typeof taskIndicator>;
type ChatState = ReturnType<typeof useChatStore.getState>;
type UIState = ReturnType<typeof useUIStore.getState>;

const isRunning = (s: ChatState, id: string) => s.sendingChatIds.has(id) || s.remoteRunningChatIds.has(id);
const isWaiting = (s: UIState, id: string) =>
  (s.pendingUserQuestions[id]?.length ?? 0) > 0 || (s.pendingConfirm[id]?.length ?? 0) > 0 || !!s.pendingDesignPick[id];

function resolve(notices: (TaskNotice | undefined)[], running: boolean[], waiting: boolean, grouped: boolean): ChatStatus {
  const current = notices.flatMap((notice, index) => {
    // A journal pause can outlive its interaction. Only the actionable UI queues may light the reminder.
    if (!notice || notice.status === 'waiting') return [];
    // A newly admitted run supersedes a previous verdict before the next poll arrives.
    return running[index] && notice.status !== 'running' ? [] : [notice];
  });
  return taskIndicator(grouped ? latestDayUnread(current) : current, running.some(Boolean), waiting);
}

/** One row's reminder. A scheduled-task row stands for several run conversations.
 *  It selects only its own chats, so a row re-renders only when its own reminder inputs change. */
export function useRowStatus(ids: string[], grouped = false): ChatStatus {
  const notices = useTaskNotificationStore(useShallow(s => ids.map(id => s.notices['chat:' + id])));
  const running = useChatStore(useShallow(s => ids.map(id => isRunning(s, id))));
  const waiting = useUIStore(s => ids.some(id => isWaiting(s, id)));
  return resolve(notices, running, waiting, grouped);
}

/** Resolves reminders for any conversation, for list-level decisions (what is waiting, what stays visible when folded).
 *  The resolver keeps its identity until a reminder input changes. */
export function useChatStatus() {
  const notices = useTaskNotificationStore(s => s.notices);
  const { sending, remote } = useChatStore(useShallow(s => ({ sending: s.sendingChatIds, remote: s.remoteRunningChatIds })));
  const { confirm, design, questions } = useUIStore(useShallow(s => ({
    confirm: s.pendingConfirm, design: s.pendingDesignPick, questions: s.pendingUserQuestions,
  })));
  return useCallback((ids: string[], grouped = false) => {
    const running = ids.map(id => sending.has(id) || remote.has(id));
    const waiting = ids.some(id => (questions[id]?.length ?? 0) > 0 || (confirm[id]?.length ?? 0) > 0 || !!design[id]);
    return resolve(ids.map(id => notices['chat:' + id]), running, waiting, grouped);
  }, [notices, sending, remote, confirm, design, questions]);
}

/** Read results and idle conversations ask for nothing, so their rows show the time instead. */
export const needsAttention = ({ status, seen }: ChatStatus) => status !== 'idle' && !seen;
