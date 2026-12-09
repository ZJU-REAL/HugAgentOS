import { useMemo } from 'react';
import { useChatStore, useUIStore } from '../../stores';
import { useCatalogStore } from '../../stores/catalogStore';
import { useTaskNotificationStore } from '../../stores/taskNotificationStore';
import { t } from '../../i18n';

const LIMIT = 5;

/** 首页「等你处理」：要你确认、回答，或者没有做完的对话。没有就不出现。 */
export function ChatAttention() {
  const chats = useChatStore((s) => s.store.chats);
  const confirms = useUIStore((s) => s.pendingConfirm);
  const picks = useUIStore((s) => s.pendingDesignPick);
  const questions = useUIStore((s) => s.pendingUserQuestions);
  const notices = useTaskNotificationStore((s) => s.notices);
  const items = useMemo(() => {
    const reasonOf = (id: string): string | undefined => {
      if (questions[id]?.length) return questions[id][0].questions[0]?.question;
      if (picks[id]) return picks[id]?.question || t('待选择设计');
      if (confirms[id]?.length) return t('{n} 项操作待确认', { n: confirms[id].length });
      const notice = notices[`chat:${id}`];
      if (notice?.status === 'waiting') return t('待回答');
      return notice?.status === 'failed' && !notice.seen ? t('未完成') : undefined;
    };
    return Object.values(chats)
      .map((chat) => ({ id: chat.id, title: chat.title, updatedAt: chat.updatedAt, reason: reasonOf(chat.id) }))
      .filter((item) => item.reason)
      .sort((a, b) => b.updatedAt - a.updatedAt)
      .slice(0, LIMIT);
  }, [chats, confirms, notices, picks, questions]);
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
