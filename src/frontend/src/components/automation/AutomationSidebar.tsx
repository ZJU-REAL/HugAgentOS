import { message } from 'antd';
import { List, Plus } from 'lucide-react';
import { AnimatePresence } from 'motion/react';
import { useMemo, useRef, useState } from 'react';
import { useLocation } from 'react-router';
import { t } from '../../i18n';
import { useRouteSubs } from '../../routing/usePanel';
import { useAutomationStore } from '../../stores/automationStore';
import { useChatStore, useSidebarOrderStore } from '../../stores';
import { chatIdFromPath } from '../../routing/navigation';
import { buildAutomationSidebarEntries } from './automationSidebarEntries';
import { compareSidebarItems } from '../../utils/sidebarOrder';
import { HistorySkeleton } from '../sidebar/ChatSidebar';
import { ChatSidebarItem } from '../sidebar/ChatSidebarItem';
import { NavItem } from '../sidebar/navigation';
import type { SidebarProps } from '../sidebar/sidebarTypes';
import { startAutomationCreationInChat } from './startAutomationCreation';

export function AutomationSidebar({ actions }: { actions: SidebarProps }) {
  const setSelectedTaskId = useAutomationStore(s => s.setSelectedTaskId);
  const [starting, setStarting] = useState(false);
  const selected = useRouteSubs()[0];
  const selectedChatId = chatIdFromPath(useLocation().pathname);
  const store = useChatStore(s => s.store);
  const loading = useChatStore(s => s.chatsLoading);
  const manualOrder = useSidebarOrderStore(s => s.order);
  const dragScopeRef = useRef<string | null>(null);
  const conversations = useMemo(() => {
    const index = new Map(manualOrder.map((id, i) => [id, i]));
    return buildAutomationSidebarEntries(store.order.map(id => store.chats[id]).filter(Boolean))
      .sort((a, b) => compareSidebarItems(a.item, b.item, index));
  }, [store, manualOrder]);
  const groupItems = conversations.map(entry => entry.item);
  const start = async () => {
    setStarting(true);
    try { await startAutomationCreationInChat(); }
    catch (error) { message.error(error instanceof Error ? error.message : t('创建失败')); }
    finally { setStarting(false); }
  };
  return <div className="jx-taskSidebar">
    <button type="button" className="jx-navItem jx-taskCreateButton" disabled={starting} onClick={() => void start()}><Plus aria-hidden="true" /><span className="jx-navItemLabel">{t('新建定时任务')}</span></button>
    <NavItem label={t('全部任务')} icon={<List />} active={!selected} onClick={() => setSelectedTaskId(null)} />
    <div className="jx-sidebarScrollArea">
      {loading ? <HistorySkeleton rows={5} /> : <AnimatePresence initial={false} mode="popLayout">
        {conversations.map(({ item, targetChatId, chatIds }) => {
          const executionChatId = selectedChatId && chatIds.includes(selectedChatId) ? selectedChatId : targetChatId;
          return <ChatSidebarItem
          key={item.automationTaskId && item.automationTaskId !== 'new' ? `task:${item.automationTaskId}` : item.id}
          item={item} groupItems={groupItems} scopeKey="automation-conversations"
          dragScopeRef={dragScopeRef} statusChatIds={chatIds}
          active={item.automationTaskId && item.automationTaskId !== 'new'
            ? selected === item.automationTaskId : selectedChatId === item.id}
          actions={{
            ...actions,
            onSelectChat: () => actions.onSelectChat(targetChatId),
            onExportChat: () => actions.onExportChat(executionChatId),
            onDeleteChat: () => actions.onDeleteChat(executionChatId),
          }}
        />;
        })}
      </AnimatePresence>}
    </div>
  </div>;
}
