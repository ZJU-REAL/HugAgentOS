import { isAutomationHistoryChat } from './history';
import type { ChatItem } from '../types';

/** A chat with content none of which the server has stored yet. */
export function isUnsavedChat(chat: Pick<ChatItem, 'messages'> | undefined): boolean {
  return !!chat?.messages?.length && !chat.messages.some((message) => message.messageId);
}

interface SessionStore {
  chats: Record<string, ChatItem>;
  order: string[];
}

/**
 * 云端会话列表回来重建侧边栏时，挑出「云端名单里没有、但必须留下」的会话：带本机标记的一律留下
 * （本机会话本来就不在云端名单里），非本机的只留本地有内容的草稿。
 *
 * `live` 是现场 store，`snapshot` 是本轮加载开始时的快照；本机会话可能在快照之后才并进来。
 */
export function preservedChatsOnRebuild(
  serverChatIds: ReadonlySet<string>,
  live: SessionStore,
  snapshot: SessionStore,
  isLocalOrigin: (id: string, chat: ChatItem) => boolean,
): { order: string[]; chats: Record<string, ChatItem> } {
  const chats: Record<string, ChatItem> = {};
  const order: string[] = [];
  for (const id of new Set([...live.order, ...snapshot.order])) {
    if (serverChatIds.has(id)) continue;
    const chat = live.chats[id] || snapshot.chats[id];
    if (!chat || isAutomationHistoryChat(chat)) continue;
    const hasMessages = Array.isArray(chat.messages) && chat.messages.length > 0;
    if (!isLocalOrigin(id, chat) && !hasMessages) continue;
    chats[id] = chat;
    order.push(id);
  }
  return { order, chats };
}
