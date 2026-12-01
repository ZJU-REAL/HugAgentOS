/**
 * Side chats ("在侧边提问") are hidden child conversations of a main chat. They live in
 * `chatStore.store.chats` like any chat so streaming, parsing and recovery are shared,
 * but never appear in the sidebar order, never get a generated title or topic, and
 * never bind a project. The backend mints their ids with this prefix.
 */
export const SIDE_CHAT_PREFIX = 'side_';

export function isSideChat(chatId: string | null | undefined): boolean {
  return typeof chatId === 'string' && chatId.startsWith(SIDE_CHAT_PREFIX);
}
