import { createContext, useContext } from 'react';
import { useChatStore } from '../stores/chatStore';

export type ConversationVariant = 'main' | 'compact';

export interface ConversationScope {
  chatId: string;
  variant: ConversationVariant;
}

/**
 * The conversation a subtree renders. The main pane provides `currentChatId`; a side chat
 * in the right sidebar provides its own id with the compact variant. Without a provider
 * (legacy mounts, public chat) components fall back to the current chat.
 */
export const ConversationScopeContext = createContext<ConversationScope | null>(null);

export function useConversationScope(): ConversationScope | null {
  return useContext(ConversationScopeContext);
}

/** The chat id this component belongs to: the enclosing conversation, else the current chat. */
export function useConversationChatId(): string {
  const scope = useContext(ConversationScopeContext);
  const currentChatId = useChatStore((s) => s.currentChatId);
  return scope?.chatId ?? currentChatId;
}

export function useIsCompactConversation(): boolean {
  return useContext(ConversationScopeContext)?.variant === 'compact';
}
