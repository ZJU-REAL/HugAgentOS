import { useMemo } from 'react';
import type { ChatMessage } from '../../types';
import { useChatStore } from '../../stores/chatStore';
import { useSideChatStore } from '../../stores/sideChatStore';
import { usePublicChat } from '../../public-chat/PublicChatContext';
import { isSideChat } from '../../utils/sideChat';
import { useSelectionToolbar } from '../common/selection/useSelectionToolbar';
import { buildSelectionActions } from './selection/messageSelectionActions';

/** Selected text in a message bubble → copy / ask in a side chat / quote it as a follow-up. */
export function useMessageSelection(m: ChatMessage, chatId: string) {
  const publicChat = usePublicChat();
  const side = isSideChat(chatId);
  // Resolve drafts at click time: subscribing every bubble to the draft would re-render them all on each keystroke.
  const onServer = useChatStore((s) => s.backendSessionIds.has(chatId));
  const parentChatId = useSideChatStore((s) => {
    if (!side) return undefined;
    for (const group of Object.values(s.byParent)) {
      const hit = group.items.find((item) => item.chat_id === chatId);
      if (hit) return hit.parent_chat_id;
    }
    return undefined;
  });
  const actions = useMemo(() => {
    const all = buildSelectionActions({
      chatId,
      message: { ts: m.ts, messageId: m.messageId, isStreaming: m.isStreaming },
      surface: side ? 'side' : 'main',
      parentChatId,
      canAskInSide: onServer,
    });
    // A public chat has no side chats.
    return publicChat ? all.filter((action) => action.key !== 'sideChat') : all;
  }, [chatId, m.ts, m.messageId, m.isStreaming, side, parentChatId, onServer, publicChat]);
  return useSelectionToolbar({ actions, enabled: !m.isStreaming });
}
