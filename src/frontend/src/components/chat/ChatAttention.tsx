import { useMemo } from 'react';
import { useChatStore } from '../../stores';
import { useCatalogStore } from '../../stores/catalogStore';
import { unreadResult, useTaskNotificationStore } from '../../stores/taskNotificationStore';
import { t } from '../../i18n';

const LIMIT = 5;

/** 首页「待处理」：只列还没看过的结果（做完或没做完）。等你回答的对话不在这里。没有就不出现。 */
export function ChatAttention() {
  const chats = useChatStore((s) => s.store.chats);
  const notices = useTaskNotificationStore((s) => s.notices);
  const items = useMemo(() => {
    const reasonOf = (id: string): string | undefined => {
      const notice = notices[`chat:${id}`];
      if (!unreadResult(notice)) return undefined;
      return notice.status === 'failed' ? t('未完成') : t('有新结果');
    };
    return Object.values(chats)
      .map((chat) => ({ id: chat.id, title: chat.title, updatedAt: chat.updatedAt, reason: reasonOf(chat.id) }))
      .filter((item) => item.reason)
      .sort((a, b) => b.updatedAt - a.updatedAt)
      .slice(0, LIMIT);
  }, [chats, notices]);
  if (items.length === 0) return null;
  const open = (id: string) => {
    useCatalogStore.getState().setPanel('chat');
    useChatStore.getState().setCurrentChatId(id);
  };
  return <section className="jx-homeSection">
    <h2>{t('待处理')}</h2>
    {items.map((item) => <button key={item.id} type="button" className="jx-homeRow" onClick={() => open(item.id)}>
      <i className="jx-homeDot" aria-hidden="true" /><span>{item.title || t('新对话')}</span><small>{item.reason}</small>
    </button>)}
  </section>;
}
