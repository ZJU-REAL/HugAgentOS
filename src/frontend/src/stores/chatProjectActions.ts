import { saveChatStoreDebounced } from '../storage';
import type { ChatItem, ChatStore as ChatStoreData } from '../types';
import type { ChatState } from './chatState';
import type { ChatActionsContext } from './chatSupport';
import { isLocalProject } from '../api';
import { t } from '../i18n';

export function createChatProjectActions({ set, get }: ChatActionsContext): Pick<ChatState, 'bindChatProject' | 'setChatRunTarget' | 'unbindChatProject'> {
  const commit = (chatId: string, mutate: (base: ChatItem) => ChatItem) => {
    const { store, currentUserId } = get(), now = Date.now();
    const base: ChatItem = store.chats[chatId] ?? { id: chatId, title: t('新对话'), createdAt: now, updatedAt: now, messages: [], favorite: false, pinned: false };
    const next: ChatStoreData = { chats: { ...store.chats, [chatId]: mutate({ ...base, updatedAt: now }) }, order: store.order };
    set({ store: next, storeRef: next });
    saveChatStoreDebounced(currentUserId, next);
  };
  return {
    bindChatProject: (chatId, projectId, projectName) =>
      commit(chatId, (c) => ({ ...c, projectId, projectName, runTarget: isLocalProject(projectId) ? 'local' : 'cloud' })),
    setChatRunTarget: (chatId, target) =>
      commit(chatId, (c) => ({ ...c, runTarget: target === 'local' ? 'local' : 'cloud' })),
    unbindChatProject: (chatId) => {
      if (!get().store.chats[chatId]) return;
      commit(chatId, (c) => { delete c.projectId; delete c.projectName; return c; });
    },
  };
}
