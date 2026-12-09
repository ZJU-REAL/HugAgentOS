import { useMemo } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { isLocalDraftChat, useChatStore } from '../../stores/chatStore';
import { useTaskNotificationStore } from '../../stores/taskNotificationStore';
import { isAutomationHistoryChat } from '../../utils/history';
import { isSideChat } from '../../utils/sideChat';

export interface ProjectActivity { title?: string; waiting: boolean }

/** 每个项目最近的对话，以及有没有对话在等用户回答。只用已经加载到本机的对话。 */
export function useProjectActivity(): Map<string, ProjectActivity> {
  // 用字符串比较：对话流式输出时标题不变，列表就不重新渲染。
  const entries = useChatStore(useShallow(state => Object.values(state.store.chats)
    .filter(chat => chat.projectId && state.backendSessionIds.has(chat.id) && !isLocalDraftChat(chat.id) && !isSideChat(chat.id) && !isAutomationHistoryChat(chat))
    .sort((a, b) => b.updatedAt - a.updatedAt)
    .map(chat => JSON.stringify([chat.projectId, chat.id, chat.title || '']))));
  const notices = useTaskNotificationStore(state => state.notices);
  return useMemo(() => {
    const result = new Map<string, ProjectActivity>();
    for (const entry of entries) {
      const [projectId, chatId, title] = JSON.parse(entry) as [string, string, string];
      const activity = result.get(projectId) || { title, waiting: false };
      activity.waiting ||= notices['chat:' + chatId]?.status === 'waiting';
      result.set(projectId, activity);
    }
    return result;
  }, [entries, notices]);
}
