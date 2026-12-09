import { deleteSession } from '../api';
import { navigateTo, pathForPanel } from '../routing/navigation';
import { isAutomationHistoryChat } from './history';
import { newDraftChatId } from '../storage';
import { useAutomationChatStore } from '../stores/automationChatStore';
import { useChatStore } from '../stores/chatStore';

/** Deletes an ordinary or scheduled-task conversation. Callers confirm first and report a failure in place. */
export async function deleteConversation(id: string) {
  if (useChatStore.getState().backendSessionIds.has(id)) await deleteSession(id);
  const chat = useChatStore.getState();
  if (chat.currentChatId === id && isAutomationHistoryChat(chat.store.chats[id])) {
    // Adopt without navigating: deleting the active task conversation stays in Scheduled Tasks.
    const nextId = chat.store.order.find(candidate => candidate !== id) || newDraftChatId(chat.currentUserId);
    chat.adoptChatFromUrl(nextId);
    useAutomationChatStore.getState().exitAutomationChat();
    navigateTo(pathForPanel('automation'), { replace: true });
  }
  chat.removeBackendSessionId(id);
  chat.removeLoadedMsgId(id);
  chat.deleteChat(id);
}
