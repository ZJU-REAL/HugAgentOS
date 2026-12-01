/**
 * Conversations currently rendered on screen besides the current chat (a side chat open in
 * the right sidebar). Stream bookkeeping that used to ask "is this the current chat?" asks
 * `isConversationOnScreen` instead, so a visible side chat can auto-send its queued turn
 * and is never evicted from memory while the user reads it.
 */
const mounted = new Map<string, number>();

export function mountConversation(chatId: string): () => void {
  mounted.set(chatId, (mounted.get(chatId) ?? 0) + 1);
  return () => {
    const next = (mounted.get(chatId) ?? 1) - 1;
    if (next <= 0) mounted.delete(chatId);
    else mounted.set(chatId, next);
  };
}

export function isConversationMounted(chatId: string): boolean {
  return mounted.has(chatId);
}

export function mountedConversationIds(): string[] {
  return [...mounted.keys()];
}
