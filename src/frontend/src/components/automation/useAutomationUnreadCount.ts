import { useShallow } from 'zustand/react/shallow';
import { useChatStore } from '../../stores';
import { latestDayUnread, unreadResult, useTaskNotificationStore } from '../../stores/taskNotificationStore';
import type { ChatStore } from '../../types';
import { automationGroupKey } from './automationSidebarEntries';

// The chat store changes identity on every streaming flush; group it once per identity,
// however many components ask.
let cached: { store: ChatStore | null; groups: string[][] } = { store: null, groups: [] };
function runGroups(store: ChatStore): string[][] {
  if (cached.store === store) return cached.groups;
  const groups = new Map<string, string[]>();
  for (const id of store.order) {
    const chat = store.chats[id];
    const key = chat && automationGroupKey(chat);
    if (!key) continue;
    const ids = groups.get(key);
    if (ids) ids.push(id); else groups.set(key, [id]);
  }
  cached = { store, groups: [...groups.values()] };
  return cached.groups;
}

/** Scheduled tasks with a run result the user has not read, for the 定时任务 module badge.
 *  It reads the same reminders as the task list's dots, so opening a run clears both. */
export function useAutomationUnreadCount(): number {
  // Joined ids stay equal while chats only stream messages, so the badge does not re-render then.
  const groups = useChatStore(useShallow(s => runGroups(s.store).map(ids => ids.join(' '))));
  // Counted inside the selector: a reminder poll re-renders the sidebar only when the count changes.
  return useTaskNotificationStore(s => groups.filter(group => latestDayUnread(group.split(' ')
    .flatMap(id => s.notices['chat:' + id] ?? [])
    // As in the task list: a journal pause is not a result, and does not set the latest day.
    .filter(n => n.status !== 'waiting')).some(unreadResult)).length);
}
