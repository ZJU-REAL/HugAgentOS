import { message } from 'antd';
import { saveChatStoreDebounced } from '../storage';
import type { ChatItem, ChatStore as ChatStoreData } from '../types';
import type { ChatState } from './chatState';
import type { ChatActionsContext } from './chatSupport';
import { isLocalProject, moveSessionToProject } from '../api';
import { forgetOpeningChatDetail } from '../hooks/openingChat';
import { t } from '../i18n';

export function createChatProjectActions({ set, get }: ChatActionsContext): Pick<ChatState, 'bindChatProject' | 'moveChatToProject' | 'setChatRunTarget' | 'unbindChatProject'> {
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
    moveChatToProject: async (chatId, project) => {
      const apply = () => project
        ? get().bindChatProject(chatId, project.projectId, project.projectName)
        : get().unbindChatProject(chatId);
      if ((get().store.chats[chatId]?.projectId ?? null) === (project?.projectId ?? null)) return;
      // 还没发过消息的新对话服务端没有记录，发第一条消息时随请求带上项目。
      if (!get().backendSessionIds.has(chatId)) { apply(); return; }
      try {
        await moveSessionToProject(chatId, project?.projectId ?? null);
      } catch (error) {
        message.error(t('移动失败：{reason}', { reason: (error as Error)?.message || t('网络异常，请重试') }));
        return;
      }
      forgetOpeningChatDetail(chatId);
      apply();
      message.success(project
        ? t('当前会话已移动到「{name}」项目下', { name: project.projectName })
        : t('当前会话已移出项目'));
    },
    setChatRunTarget: (chatId, target) =>
      commit(chatId, (c) => ({ ...c, runTarget: target === 'local' ? 'local' : 'cloud' })),
    unbindChatProject: (chatId) => {
      if (!get().store.chats[chatId]) return;
      commit(chatId, (c) => { delete c.projectId; delete c.projectName; return c; });
    },
  };
}
