import { useEffect, useState } from 'react';
import { getChatDetail, isLocalChat, registerLocalChat } from '../../api';
import { getOpeningChatDetail } from '../../hooks/openingChat';
import type { ChatForkOrigin } from '../../api/chatForks';
import { useChatStore } from '../../stores/chatStore';
import { t } from '../../i18n';

/** Source metadata is a historical label; access to the original is checked separately. */
export function ChatForkBanner({ chatId }: { chatId: string }) {
  const actor = useChatStore((state) => state.currentUserId);
  // 服务端还没有这段对话（新草稿、首条消息还在发）时问详情必然 404；建档后再问。
  const known = useChatStore((state) => state.backendSessionIds.has(chatId));
  const [state, setState] = useState<{ chatId: string; actor: string | null; origin: ChatForkOrigin; accessible: boolean } | null>(null);
  useEffect(() => {
    if (!known) return;
    let cancelled = false;
    void (async () => {
      try {
        const detail = await getOpeningChatDetail(chatId);
        const value = detail.metadata?.fork;
        if (!value || typeof value !== 'object' || cancelled) return;
        const origin = value as ChatForkOrigin;
        if (typeof origin.source_chat_id !== 'string' || typeof origin.source_title !== 'string') return;
        setState({ chatId, actor, origin, accessible: false });
        if (isLocalChat(chatId)) registerLocalChat(origin.source_chat_id);
        try {
          await getChatDetail(origin.source_chat_id);
          if (!cancelled) setState({ chatId, actor, origin, accessible: true });
        } catch { /* A deleted or inaccessible source remains a non-interactive historical label. */ }
      } catch { /* Ordinary chats and unavailable metadata need no banner. */ }
    })();
    return () => { cancelled = true; };
  }, [chatId, actor, known]);
  if (!state || state.chatId !== chatId || state.actor !== actor) return null;
  const title = state.origin.source_title || t('原聊天');
  return <div className="jx-chatForkBanner" role="status">
    <span>{t('以上内容来自')}</span>
    {state.accessible ? <button type="button" title={t('打开原聊天')}
      onClick={() => useChatStore.getState().setCurrentChatId(state.origin.source_chat_id)}>{title}</button> : <span>{title}</span>}
    <span>{t('，此处为分支起点')}</span>
  </div>;
}
