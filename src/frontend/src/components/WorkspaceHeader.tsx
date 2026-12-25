import type { ReactNode } from 'react';
import { message } from 'antd';
import { Activity, Menu, PanelRight, SquarePen } from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { t } from '../i18n';
import { useChatStore } from '../stores/chatStore';
import { useProjectStore } from '../stores/projectStore';
import { useRunMonitorStore } from '../stores/runMonitorStore';
import { ChatShareScope, ChatTopbarMenu } from './chat';
import { isHybridDual, isLocalChat, isLocalProject } from '../api/core';
import { LocalTag } from './desktop/hybrid/LocationSwitch';
import { LAYOUT_ITEMS } from './sidebar/items';
import { IconButton, confirmDanger } from './ui';
import type { useAppController } from '../hooks/useAppController';

type Controller = ReturnType<typeof useAppController>;

/** 白卡外面的顶条。对话页放项目、对话名和工具；其他页面留一条空的 .jx-frameTop，由页面用 FrameTop 往里放。 */
export function WorkspaceHeader({ state, showRunMonitorToggle }: { state: Controller; showRunMonitorToggle: boolean }) {
  const { panel, title, showHeader, showChatHeader, chatSurface, openMobileSidebar, handleNewChat } = state;
  const menu = <IconButton className="jx-mobileMenuBtn" label={t('打开侧边栏')} icon={<Menu />} onClick={openMobileSidebar} />;
  const newChat = <IconButton className="jx-mobileNewChatBtn" label={t('新建对话')} icon={<SquarePen />} onClick={handleNewChat} />;
  if (showChatHeader) return <ChatHeader state={state} showRunMonitorToggle={showRunMonitorToggle} menu={menu} newChat={newChat} />;
  return <>
    <header className="jx-mobileHeader">
      {menu}
      <span className="jx-chatTopbarTitle">{chatSurface ? t('新对话') : LAYOUT_ITEMS[panel]?.label || title}</span>
      {newChat}
    </header>
    <div className="jx-frameTop">{showHeader && <span className="jx-chatTopbarTitle">{title}</span>}</div>
  </>;
}

function ChatHeader({ state, showRunMonitorToggle, menu, newChat }: {
  state: Controller; showRunMonitorToggle: boolean; menu: ReactNode; newChat: ReactNode;
}) {
  // Subscribing to these fields only keeps a streaming reply from re-rendering the header.
  const chat = useChatStore(useShallow(s => {
    const current = s.store.chats[s.currentChatId];
    // runTarget: the local/cloud badge reads routing state derived from it.
    return current && { id: current.id, title: current.title, projectId: current.projectId, agentName: current.agentName, runTarget: current.runTarget };
  }));
  const monitorOpen = useRunMonitorStore(s => s.open);
  const toggleMonitor = useRunMonitorStore(s => s.toggle);
  const remove = (id: string) => confirmDanger({
    title: t('删除这段对话？'), content: t('删除后不可恢复。'),
    onOk: () => state.deleteChat(id).catch((error: Error) => { message.error(error.message || t('删除失败')); throw error; }),
  });
  return <header className="jx-chatTopbar">
    {menu}
    {chat?.projectId && <>
      <button type="button" className="jx-chatTopbarProject" onClick={() => { void useProjectStore.getState().openProject(chat.projectId!); }}>{state.chatProjectName || t('项目')}</button>
      <span className="jx-chatTopbarSep">/</span>
    </>}
    <span className="jx-chatTopbarTitle">{chat?.title || t('对话')}</span>
    {chat && <LocationBadge chatId={chat.id} projectId={chat.projectId} />}
    {chat?.agentName && <span className="jx-headerTopicTag">{chat.agentName}</span>}
    {chat?.projectId && <ChatShareScope chatId={chat.id} />}
    <div className="jx-chatTopbarTools">
      {chat && <ChatTopbarMenu chatId={chat.id} onCommitRename={state.commitRenameChat} onTogglePinned={state.toggleChatPinned}
        onToggleFavorite={state.toggleChatFavorite} onExport={state.exportChatRecord} onDelete={remove} />}
      {showRunMonitorToggle && <IconButton className="jx-runMonitorToggle" label={t('运行监控')} icon={<Activity />} active={monitorOpen} onClick={toggleMonitor} />}
      {!state.canvasOpen && <IconButton className="jx-rightSidebarToggle" label={t('展开右侧面板')} icon={<PanelRight />} onClick={state.handleRightSidebarToggle} />}
    </div>
    {newChat}
  </header>;
}

const HOME = /^(?:\/Users\/[^/]+|\/home\/[^/]+|[A-Za-z]:[\\/]Users[\\/][^\\/]+)(?=[\\/]|$)/;

/** In local + cloud mode, marks a conversation that runs on this machine, with its folder. Cloud conversations show nothing. */
function LocationBadge({ chatId, projectId }: { chatId: string; projectId?: string | null }) {
  const path = useProjectStore(s => (projectId && s.list.find(p => p.project_id === projectId)?.local_path) || '');
  if (!isHybridDual() || !(isLocalChat(chatId) || isLocalProject(projectId))) return null;
  return <LocalTag name={path.replace(HOME, '~') || undefined} />;
}
