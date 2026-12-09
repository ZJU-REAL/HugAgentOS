import { useEffect, useState } from 'react';
import { Button } from 'antd';
import { authFetch, chatTargetHeaders } from '../../api';
import { parseHistoryMessage } from '../../hooks/chatHistoryMessage';
import { t } from '../../i18n';
import { useChatStore } from '../../stores';
import type { ChatItem, ChatMessage } from '../../types';
import { API_BASE } from '../../utils/apiBase';
import { highlightKeyword } from '../../utils/highlight';
import { MarkdownHtml } from '../common/MarkdownHtml';

const PAGE_SIZE = 20;

/** The latest messages of the selected result, read without touching the open conversation. */
export function SearchPreview({ item, keyword, onOpen }: { item: ChatItem; keyword: string; onOpen: () => void }) {
  const [messages, setMessages] = useState<ChatMessage[] | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const loaded = useChatStore.getState().store.chats[item.id]?.messages;
    setFailed(false);
    if (loaded?.length || item.id.startsWith('automation:')) { setMessages(loaded ?? []); return; }
    setMessages(null);
    const controller = new AbortController();
    // Moving through the list with the arrow keys should not request every row it passes.
    const timer = setTimeout(async () => {
      try {
        const response = await authFetch(`${API_BASE}/v1/chats/${item.id}/messages?page=1&page_size=${PAGE_SIZE}&order=desc`,
          { signal: controller.signal, headers: { ...chatTargetHeaders(item.id) } });
        if (!response.ok) throw new Error(String(response.status));
        const payload = await response.json();
        setMessages((payload?.data?.items ?? []).map(parseHistoryMessage));
      } catch {
        if (!controller.signal.aborted) setFailed(true);
      }
    }, 150);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [item.id]);

  return <section className="jx-searchPreview" aria-label={t('对话预览')}>
    <header><h2>{item.title || t('对话')}</h2><Button type="primary" size="small" onClick={onOpen}>{t('打开')}</Button></header>
    {failed ? <p>{t('内容读取失败')}</p>
      : !messages ? <div className="jx-searchSkeleton" aria-busy="true">{[0, 1, 2].map(i => <div key={i} className="jx-skeletonBlock" />)}</div>
      : messages.slice(-PAGE_SIZE).map(message => message.role === 'user'
        ? <div key={message.uid} className="jx-searchMine">{highlightKeyword(message.content, keyword)}</div>
        : message.content && <MarkdownHtml key={message.uid} className="jx-md" markdown={message.content} />)}
  </section>;
}
