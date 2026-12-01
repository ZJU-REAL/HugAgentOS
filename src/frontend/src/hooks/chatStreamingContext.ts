import { createContext, useContext } from 'react';
import type { useStreaming } from './useStreaming';

/** The chat-id explicit streaming API (send / abort / regenerate / queue / recovery). */
export type ChatStreamingActions = ReturnType<typeof useStreaming>;

/**
 * Provided once at the app shell so conversations rendered outside the main pane (a side
 * chat in the right sidebar) drive the same stream pipeline as the main chat, bound to
 * their own chat id.
 */
export const ChatStreamingContext = createContext<ChatStreamingActions | null>(null);

export function useChatStreamingActions(): ChatStreamingActions | null {
  return useContext(ChatStreamingContext);
}
