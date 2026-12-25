import { useCallback } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { useChatStore, useUIStore } from '../../stores';
import { latestDayUnread, taskIndicator, useTaskNotificationStore, type TaskNotice } from '../../stores/taskNotificationStore';

export type ChatStatus = ReturnType<typeof taskIndicator>;
type ChatState = ReturnType<typeof useChatStore.getState>;
type UIState = ReturnType<typeof useUIStore.getState>;

const isRunning = (s: Pick<ChatState, 'sendingChatIds' | 'remoteRunningChatIds'>, id: string) => s.sendingChatIds.has(id) || s.remoteRunningChatIds.has(id);
const isWaiting = (s: Pick<UIState, 'pendingUserQuestions' | 'pendingConfirm' | 'pendingDesignPick'>, id: string) =>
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
  const chat = useChatStore(useShallow(s => ({ sendingChatIds: s.sendingChatIds, remoteRunningChatIds: s.remoteRunningChatIds })));
  const ui = useUIStore(useShallow(s => ({
    pendingConfirm: s.pendingConfirm, pendingDesignPick: s.pendingDesignPick, pendingUserQuestions: s.pendingUserQuestions,
  })));
  return useCallback((id: string) =>
    resolve([notices['chat:' + id]], [isRunning(chat, id)], isWaiting(ui, id), false), [notices, chat, ui]);
}

/** Read results and idle conversations ask for nothing, so their rows show the time instead. */
export const needsAttention = ({ status, seen }: ChatStatus) => status !== 'idle' && !seen;
