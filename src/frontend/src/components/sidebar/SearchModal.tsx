import { isImeKey } from '../../utils/ime';
import { Button, Dropdown, Input, message, Modal, type InputRef } from 'antd';
import { Bot, Check, ChevronDown, Plus, Search } from 'lucide-react';
import { useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import type { SearchResultItem } from '../../api';
import { getAutomationRuns } from '../../api';
import { t } from '../../i18n';
import { navigateTo,pathForAutomationChat } from '../../routing/navigation';
import { useAutomationChatStore,useChatStore,useUIStore } from '../../stores';
import { useAutomationStore } from '../../stores/automationStore';
import type { HistoryTimeFilter } from '../../stores/uiStore';
import type { ChatItem, ChatStore } from '../../types';
import { highlightKeyword } from '../../utils/highlight';
import {
buildSearchChatItems,
getHistoryGroupKey,isAutomationHistoryChat,
matchesTimeFilter,
} from '../../utils/history';
import { SearchPreview } from './SearchPreview';
import { formatListTime } from '../../utils/listTime';

interface SearchModalProps {
  onNewChat: () => void;
  onSelectChat: (id: string) => void;
  onSelectSearchResult: (item: SearchResultItem) => void;
}

const TIME_OPTIONS = [
  { value: 'all', label: t('全部时间') },
  { value: 'today', label: t('今天') },
  { value: '7d', label: t('近 7 天') },
  { value: '30d', label: t('近 30 天') },
];

const TYPE_OPTIONS = [
  { value: 'all', label: t('全部') },
  { value: 'normal', label: t('普通对话') },
  { value: '_mode:agent', label: t('智能体') },
  { value: '_mode:plan', label: t('计划') },
  { value: '_mode:automation', label: t('定时任务') },
];

const GROUP_ORDER: Array<'today' | 'yesterday' | 'week' | 'month' | 'older'> =
  ['today', 'yesterday', 'week', 'month', 'older'];
const GROUP_LABELS: Record<string, string> = {
  today: t('今天'), yesterday: t('昨天'), week: t('近 7 天'), month: t('近 30 天'), older: t('更早'),
};

function matchesTypeFilter(item: ChatItem, type: string): boolean {
  if (type === 'all') return true;
  const isAuto = isAutomationHistoryChat(item);
  const isAgent = !!item.agentName;
  const isPlan = !!item.planChat;
  if (type === '_mode:automation') return isAuto;
  if (type === '_mode:agent') return isAgent;
  if (type === '_mode:plan') return isPlan;
  if (type === 'normal') return !isAuto && !isAgent && !isPlan;
  return true;
}

/** Where a conversation came from, when it is not an ordinary one. Agent chats get an icon before the title instead. */
const sourceLabel = (item: ChatItem) => item.automationRun ? t('定时任务') : !item.agentName && item.planChat ? t('计划') : '';

const NO_CHATS: ChatStore['chats'] = {};

export function SearchModal({ onNewChat, onSelectChat, onSelectSearchResult }: SearchModalProps) {
  // ── Fine-grained subscriptions, to avoid useUIStore() grabbing the whole object wholesale and re-rendering on every unrelated UI state change ──
  const searchModalOpen = useUIStore((s) => s.searchModalOpen);
  const closeSearchModal = useUIStore((s) => s.closeSearchModal);
  const searchKeyword = useUIStore((s) => s.searchKeyword);
  const setSearchKeyword = useUIStore((s) => s.setSearchKeyword);
  const searchResults = useUIStore((s) => s.searchResults);
  const searchLoading = useUIStore((s) => s.searchLoading);
  const historyTimeFilter = useUIStore((s) => s.historyTimeFilter);
  const setHistoryTimeFilter = useUIStore((s) => s.setHistoryTimeFilter);
  const historyTopicFilter = useUIStore((s) => s.historyTopicFilter);
  const setHistoryTopicFilter = useUIStore((s) => s.setHistoryTopicFilter);

  // store is a large object, triggered on every streaming token update; narrowing to order + chats references reduces re-renders
  const storeOrder = useChatStore((s) => s.store.order);
  // Hidden modal: a stable empty map, so streaming commits don't rebuild the list behind it.
  // `shown` latches on as soon as the modal opens and keeps the data live until the exit
  // animation finishes (afterOpenChange(false)), so a quick close never flashes an empty list.
  const [shown, setShown] = useState(false);
  if (searchModalOpen && !shown) setShown(true);
  const storeChats = useChatStore((s) => (shown ? s.store.chats : NO_CHATS));
  const tasks = useAutomationStore((s) => s.tasks);
  const sidebarPrefs = useAutomationChatStore((s) => s.sidebarPrefs);
  const enterAutomationChat = useAutomationChatStore((s) => s.enterAutomationChat);

  const inputRef = useRef<InputRef>(null);

  // Search spans all modules; the ordinary chat sidebar only contains its own conversations.
  const allItems = useMemo<ChatItem[]>(
    () => buildSearchChatItems({ chats: storeChats, order: storeOrder }, tasks, sidebarPrefs),
    [storeChats, storeOrder, tasks, sidebarPrefs],
  );

  const hasKeyword = !!searchKeyword.trim();
  const timeFilterActive = historyTimeFilter !== 'all';
  const typeFilterActive = historyTopicFilter !== 'all';

  // Browse list (no keyword): run filters over the local allItems
  const filteredBrowseItems = useMemo(() => {
    return allItems
      .filter((item) => matchesTimeFilter(item.updatedAt || item.createdAt, historyTimeFilter))
      .filter((item) => matchesTypeFilter(item, historyTopicFilter))
      .sort((a, b) => {
        const pinDiff = Number(!!b.pinned) - Number(!!a.pinned);
        if (pinDiff !== 0) return pinDiff;
        return (b.updatedAt || 0) - (a.updatedAt || 0);
      });
  }, [allItems, historyTimeFilter, historyTopicFilter]);

  // Search results must also be filtered (the keyword comes from useChatSearch's debounced fetch)
  const filteredSearchResults = useMemo(() => {
    return searchResults
      .filter((item) => matchesTimeFilter(item.updatedAt || item.createdAt, historyTimeFilter))
      .filter((item) => matchesTypeFilter(item as ChatItem, historyTopicFilter));
  }, [searchResults, historyTimeFilter, historyTopicFilter]);

  // Grouping (only used when not in flatMode)
  const groupedItems = useMemo(() => {
    const groups: Record<string, ChatItem[]> = {
      today: [], yesterday: [], week: [], month: [], older: [],
    };
    filteredBrowseItems.forEach((item) => {
      const ts = item.updatedAt || item.createdAt || 0;
      groups[getHistoryGroupKey(ts)].push(item);
    });
    return GROUP_ORDER
      .map((key) => ({ key, label: GROUP_LABELS[key], items: groups[key] }))
      .filter((g) => g.items.length > 0);
  }, [filteredBrowseItems]);

  // Unified item click: automation items need to fetch runs first, regular items go through onSelectChat
  const handlePickItem = async (item: ChatItem) => {
    closeSearchModal();
    if (item.automationTaskId && !item.id.startsWith('automation:')) {
      navigateTo(pathForAutomationChat(item.automationTaskId, item.id));
      return;
    }
    if (item.automationRun && item.automationTaskId) {
      try {
        const runs = await getAutomationRuns(item.automationTaskId, 50);
        enterAutomationChat(item.automationTaskId, item.title, runs, runs.find(run => run.chat_id === item.id)?.run_id);
      } catch (e) { message.error(e instanceof Error ? e.message : t('加载失败')); }
    } else {
      onSelectChat(item.id);
    }
  };

  // Search hit: an automation hit must go through the same entry point as handlePickItem (fetch runs + enterAutomationChat),
  // otherwise it just materializes a chat shell (onSelectSearchResult).
  const handlePickSearchResult = (item: SearchResultItem) => {
    if (item.automationRun && item.automationTaskId) {
      void handlePickItem(item);
      return;
    }
    closeSearchModal();
    onSelectSearchResult(item);
  };

  const handleNewChat = () => {
    closeSearchModal();
    onNewChat();
  };

  const groups: Array<{ key: string; label?: string; items: ChatItem[] }> = hasKeyword ? [{ key: 'results', items: filteredSearchResults }]
    : timeFilterActive ? [{ key: 'recent', items: filteredBrowseItems }] : groupedItems;
  const items = groups.flatMap(group => group.items);
  const [selectedId, setSelectedId] = useState('');
  const selected = items.find(item => item.id === selectedId) ?? items[0];
  const open = (item: ChatItem) => hasKeyword ? handlePickSearchResult(item as SearchResultItem) : void handlePickItem(item);
  const navigate = (event: KeyboardEvent) => {
    if (!selected || isImeKey(event)) return;
    if (event.key === 'Enter') { event.preventDefault(); open(selected); }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    event.preventDefault();
    const next = items[items.indexOf(selected) + (event.key === 'ArrowDown' ? 1 : -1)];
    if (!next) return;
    setSelectedId(next.id);
    document.getElementById('search-' + next.id)?.scrollIntoView({ block: 'nearest' });
  };

  const renderRow = (item: ChatItem): ReactNode => {
    const snippet = hasKeyword && (item as SearchResultItem).match_type === 'content' ? (item as SearchResultItem).matched_snippet : undefined;
    return <button type="button" key={item.id} id={'search-' + item.id} className={`jx-searchItem${item === selected ? ' active' : ''}`}
      onMouseMove={() => setSelectedId(item.id)} onFocus={() => setSelectedId(item.id)} onClick={() => open(item)}>
      {item.agentName && <span className="jx-searchItemAgent" role="img" aria-label={item.agentName} title={item.agentName}><Bot /></span>}
      <span className="jx-searchItemText">
        <span>{highlightKeyword(item.title || t('对话'), searchKeyword)}</span>
        {snippet && <small>{highlightKeyword(snippet, searchKeyword)}</small>}
      </span>
      <span className="jx-searchItemEnd">{sourceLabel(item) || (hasKeyword && formatListTime(item.updatedAt || item.createdAt))}</span>
    </button>;
  };

  const loading = hasKeyword && searchLoading;
  const timeLabel = TIME_OPTIONS.find(option => option.value === historyTimeFilter)?.label;
  const filtered = timeFilterActive || typeFilterActive;
  return (
    <Modal open={searchModalOpen} onCancel={closeSearchModal} footer={null} closable={false} width={920} destroyOnHidden
      className="jx-searchModal" style={{ top: 120 }} aria-label={t('搜索对话')}
      // Focus only after the enter transition finishes, to avoid focus stealing the transition
      afterOpenChange={isOpen => { if (isOpen) inputRef.current?.focus(); else setShown(false); }}>
      <Input ref={inputRef} variant="borderless" className="jx-searchInput" prefix={<Search />} placeholder={t('搜索对话')}
        aria-label={t('搜索对话')} value={searchKeyword} onChange={event => setSearchKeyword(event.target.value)} onKeyDown={navigate} />
      <div className="jx-searchFilters">
        {TYPE_OPTIONS.map(({ value, label }) => <Button key={value} type="text" size="small" aria-pressed={historyTopicFilter === value}
          className={historyTopicFilter === value ? 'is-on' : undefined} onClick={() => setHistoryTopicFilter(value)}>{label}</Button>)}
        <Dropdown trigger={['click']} placement="bottomRight" menu={{ items: TIME_OPTIONS.map(({ value, label }) => ({
          key: value, label, extra: value === historyTimeFilter ? <Check /> : undefined, onClick: () => setHistoryTimeFilter(value as HistoryTimeFilter),
        })) }}>
          <Button type="text" size="small" className="jx-searchTime">{timeLabel}<ChevronDown /></Button>
        </Dropdown>
      </div>
      <div className="jx-searchBody">
        <div className="jx-searchList">
          {!hasKeyword && !filtered && <button type="button" className="jx-searchItem" onClick={handleNewChat}><Plus aria-hidden="true" />{t('新建对话')}</button>}
          {loading ? <div className="jx-searchSkeleton" aria-busy="true">{[0, 1, 2, 3, 4, 5].map(i => <div key={i} className="jx-skeletonBlock" />)}</div>
            : items.length ? groups.map(group => <div key={group.key}>{group.label && <h3>{group.label}</h3>}{group.items.map(renderRow)}</div>)
            : <div className="jx-searchNone" role="status">
              <span>{timeFilterActive ? t('{time}内无匹配结果', { time: timeLabel ?? '' }) : t('无匹配结果')}</span>
              <div>
                {filtered && <Button type="primary" size="small" onClick={() => { setHistoryTimeFilter('all'); setHistoryTopicFilter('all'); }}>{t('清除筛选')}</Button>}
                <Button size="small" onClick={handleNewChat}>{t('新建对话')}</Button>
              </div>
            </div>}
        </div>
        {selected && !loading && <SearchPreview item={selected} keyword={searchKeyword} onOpen={() => open(selected)} />}
      </div>
    </Modal>
  );
}
