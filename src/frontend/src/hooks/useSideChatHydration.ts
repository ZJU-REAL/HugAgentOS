import { useEffect } from 'react';
import { isLocalDraftChat, useAuthStore } from '../stores';
import { useSideChatStore } from '../stores/sideChatStore';
import { isSideChat } from '../utils/sideChat';

/** Opening a chat loads its side chats, so the run monitor can list and reopen them. */
export function useSideChatHydration(chatId: string) {
  const authUserId = useAuthStore((s) => s.authUser?.user_id);
  useEffect(() => {
    if (!authUserId || !chatId || isSideChat(chatId) || chatId.startsWith('automation:')) return;
    // A browser-only draft has no server record, so it has no side chats either.
    if (isLocalDraftChat(chatId)) return;
    void useSideChatStore.getState().hydrate(chatId);
  }, [chatId, authUserId]);
}
