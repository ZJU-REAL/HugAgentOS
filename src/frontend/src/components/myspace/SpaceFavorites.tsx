import { useEffect, useState, useRef } from 'react';
import { Button, message } from 'antd';
import { RefreshCw, Star, StarOff } from 'lucide-react';
import { getAutomationRuns, updateSession, getSession } from '../../api';
import { t } from '../../i18n';
import { useCatalogStore, useChatStore } from '../../stores';
import { useAutomationChatStore } from '../../stores/automationChatStore';
import { useMySpaceStore } from '../../stores/mySpaceStore';
import type { ResourceItem } from '../../types';
import { formatListTime } from '../../utils/listTime';
import { undoToast } from '../common/undoToast';
import { Blank, FrameTop, IconButton, List, ListSkeleton, Page, Row, SearchAction, Split } from '../ui';
import { reloadChatHistory } from '../../hooks/chatHistoryLoader';
import { useResetOnChange } from '../../hooks/useResetOnChange';
import { ConversationView } from '../chat/ConversationView';

const automationId = (item: ResourceItem) => item.source_chat_id?.startsWith('automation:') ? item.source_chat_id.slice('automation:'.length) : null;

function openFavorite(item: ResourceItem) {
  const automation = useAutomationChatStore.getState();
  const task = automationId(item);
  if (task) {
    void getAutomationRuns(task, 50).then(runs => automation.enterAutomationChat(task, item.source_chat_title || item.name || t('定时任务'), runs))
      .catch(error => message.error(String(error)));
  } else if (item.source_chat_id) {
    if (automation.activeGroup) automation.exitAutomationChat();
    useChatStore.getState().setCurrentChatId(item.source_chat_id);
    useCatalogStore.getState().setPanel('chat');
  }
}

export function SpaceFavorites() {
  const { favorites, loading, favHasMore, searchKeyword, fetchFavorites, loadMore, setSearchKeyword, unfavoriteChat, removeFavorite } = useMySpaceStore();
  const [opened, setOpened] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  useEffect(() => {
    const timer = setTimeout(() => { setSearchKeyword(query.trim()); void fetchFavorites(true); }, query ? 300 : 0);
    return () => clearTimeout(timer);
  }, [query, fetchFavorites, setSearchKeyword]);
  useEffect(() => () => setSearchKeyword(''), [setSearchKeyword]);
  const current = favorites.find(item => item.id === opened);

  async function remove(item: ResourceItem) {
    const chat = item.source_chat_id;
    if (!chat) return;
    try {
      await unfavoriteChat(chat);
      removeFavorite(chat);
      undoToast(t('已取消收藏'), () => {
        const task = automationId(item);
        const restore = task ? Promise.resolve(useAutomationChatStore.getState().setSidebarFavorite(task, true)) : updateSession(chat, { favorite: true });
        void restore.then(() => fetchFavorites(true)).catch(error => message.error(String(error)));
      });
    } catch (error) { void message.error(String(error)); }
  }

  const list = <Page className="jx-spacePage" title={t('会话收藏')} actions={<>
    <SearchAction value={query} onChange={setQuery} />
    <IconButton label={t('刷新')} icon={<RefreshCw />} onClick={() => void fetchFavorites(true)} />
  </>}>
    {loading && !favorites.length ? <ListSkeleton />
      : favorites.length ? <List>{favorites.map(item => <Row key={item.id} title={item.name || item.source_chat_title || t('对话')} selected={item.id === opened}
        end={formatListTime(item.created_at)} onClick={() => automationId(item) ? openFavorite(item) : setOpened(item.id)}
        actions={<IconButton label={t('取消收藏')} icon={<StarOff />} onClick={() => void remove(item)} />} />)}</List>
      : searchKeyword ? <Blank inline title={t('未找到“{name}”', { name: searchKeyword })} action={<Button size="small" onClick={() => setQuery('')}>{t('清除搜索')}</Button>} />
      : <Blank icon={<Star />} title={t('暂无收藏')} />}
    {favHasMore && <Button type="text" className="jx-spaceMore" loading={loading} onClick={() => void loadMore()}>{t('加载更多')}</Button>}
  </Page>;

  return <Split list={list}>{current?.source_chat_id && <>
    <FrameTop onBack={() => setOpened(null)} title={current.name} offset={452}>
      <Button type="text" size="small" onClick={() => openFavorite(current)}>{t('继续对话')}</Button>
      <IconButton label={t('取消收藏')} icon={<Star />} onClick={() => void remove(current)} />
    </FrameTop>
    <ConversationPreview chatId={current.source_chat_id} onContinue={() => openFavorite(current)} />
  </>}</Split>;
}

const noExport = async () => {};

/** 只看不聊：在列表旁边读一段对话。 */
function ConversationPreview({ chatId, onContinue }: { chatId: string; onContinue: () => void }) {
  const [state, setState] = useState<'loading' | 'ready' | 'failed'>('loading');
  const [attempt, setAttempt] = useState(0);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const chatListRef = useRef<HTMLDivElement>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  useResetOnChange([chatId, attempt], () => setState('loading'));
  useEffect(() => {
    let active = true;
    void (async () => {
      const chats = useChatStore.getState();
      if (!chats.store.chats[chatId]) {
        const chat = await getSession(chatId);
        if (!active) return;
        chats.updateStore(value => ({ ...value, chats: { ...value.chats, [chatId]: chat } }));
      }
      if (!await reloadChatHistory(chatId)) throw new Error(chatId);
      if (active) setState('ready');
    })().catch(() => { if (active) setState('failed'); });
    return () => { active = false; };
  }, [chatId, attempt]);
  if (state === 'loading') return <div className="jx-spacePreviewState"><ListSkeleton rows={4} /></div>;
  if (state === 'failed') return <div className="jx-spacePreviewState"><Blank inline error title={t('对话加载失败')}
    onRetry={() => setAttempt(value => value + 1)} /></div>;
  return <ConversationView key={chatId} chatId={chatId} variant="compact" className="jx-spacePreview" composerOverride={<></>}
    send={onContinue} exportChatRecord={noExport} handleFileSelect={() => {}} removeFile={() => {}}
    inputRef={inputRef} fileInputRef={fileInputRef} chatListRef={chatListRef} messagesEndRef={messagesEndRef} />;
}
