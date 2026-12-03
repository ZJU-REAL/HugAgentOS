import type { ChatItem } from '../../types';
import { isAutomationHistoryChat } from '../../utils/history';

interface AutomationSidebarEntry {
  item: ChatItem;
  targetChatId: string;
  chatIds: string[];
}

/** The task-list entry a conversation belongs to, or null when it is not listed there. */
export function automationGroupKey(chat: ChatItem): string | null {
  if (!isAutomationHistoryChat(chat)) return null;
  if (chat.automationTaskId === 'new' && chat.messages.length === 0) return null;
  // Setup conversations and legacy runs have no individual task identity.
  return chat.automationTaskId && chat.automationTaskId !== 'new'
    ? `task:${chat.automationTaskId}` : `chat:${chat.id}`;
}

/** Keep a stable conversation as the sidebar anchor; navigation opens the newest execution. */
export function buildAutomationSidebarEntries(chats: ChatItem[]): AutomationSidebarEntry[] {
  const groups = new Map<string, ChatItem[]>();
  for (const chat of chats) {
    const key = automationGroupKey(chat);
    if (!key) continue;
    const group = groups.get(key);
    if (group) group.push(chat);
    else groups.set(key, [chat]);
  }
  return Array.from(groups.values(), group => {
    const chronological = [...group].sort((a, b) => a.createdAt - b.createdAt || a.id.localeCompare(b.id));
    const anchor = chronological[0];
    const latest = chronological[chronological.length - 1];
    return {
      item: { ...anchor, updatedAt: Math.max(...group.map(chat => chat.updatedAt)) },
      targetChatId: latest.id,
      chatIds: chronological.map(chat => chat.id),
    };
  });
}
