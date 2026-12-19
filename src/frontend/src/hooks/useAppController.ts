import { configureReadSync, useTaskNotificationStore } from '../stores/taskNotificationStore';
import { getApiUrl } from '../api';
import { markChatRead, markPersonalRead } from '../sidebarStatusApi';
configureReadSync({ chat: markChatRead, personal: markPersonalRead });
import { usePersonalAgentNotifications } from '../personalAgentEdition';
import {
  message
} from 'antd';
import 'highlight.js/styles/github.css';
import { useCallback, useEffect, useRef } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { listenForFolderProjects } from '../desktop/folderMenu';
import { t } from '../i18n';
import { isConversationPath, panelFromPath } from '../routing/navigation';
import { usePanel } from '../routing/usePanel';
import { projectOverviewId } from '../stores/chatStore';
import { useProjectListBootstrap } from './useProjectListBootstrap';
import { useAppBootstrap } from './useAppBootstrap';
import { useChatRecovery } from './useChatRecovery';
import { useSideChatHydration } from './useSideChatHydration';
import { useChatSearch } from './useChatSearch';
import { useChatViewport } from './useChatViewport';

/* styles loaded via styles/index.ts in main.tsx */
import type { SearchResultItem } from '../api';
import { useChatActions, useChatInit, useStreaming } from '../hooks';
import { usePageConfig, usePageConfigAll, usePageConfigPolling } from '../hooks/usePageConfig';
import {
  useAuthStore,
  useAutomationChatStore,
  useCanvasStore,
  useCatalogStore,
  useChatStore,
  useEditionStore,
  useUIStore
} from '../stores';
import { useDeploymentModeStore } from '../stores/deploymentModeStore';
import { useProjectStore } from '../stores/projectStore';
import type { ChatItem, PanelKey } from '../types';
import { isImeKey } from '../utils/ime';
import { DESKTOP_OPEN_PROJECT_FOLDER_EVENT } from '../constants/events';
import { PENDING_PROJECT_FOLDER_KEY } from '../constants/storage';


export function useAppController() {
  useTaskReminderScope();
  usePersonalAgentNotifications();
  usePageConfigPolling();
  const pageConfig = usePageConfigAll();
  const panelTitles = pageConfig.navigation.panel_titles;
  const brandName = usePageConfig('branding.product_name', 'HugAgentOS');
  const authUserId = useAuthStore((s) => s.authUser?.user_id);
  const {
    detailModal, setDetailModal,
    siderCollapsed, setSiderCollapsed,
  } = useUIStore(useShallow((s) => ({
    detailModal: s.detailModal, setDetailModal: s.setDetailModal,
    siderCollapsed: s.siderCollapsed, setSiderCollapsed: s.setSiderCollapsed,
  })));
  // Subscribe to primitives derived from the current chat only: streaming replies (in this chat
  // or any other) must not re-render the whole application shell. The header subscribes to its
  // own fields in components/AppWorkspace.tsx.
  const {
    currentChatId, setCurrentChatId,
    toolResultPanel, setToolResultPanel,
    isChatLoadingFromBackend, hasMessages, chatProjectId, cachedProjectName, overviewChatProjectId,
  } = useChatStore(useShallow((s) => {
    const current = s.store.chats[s.currentChatId] as ChatItem | undefined;
    return {
      hasMessages: !!current?.messages.length,
      chatProjectId: current?.projectId,
      cachedProjectName: current?.projectName,
      overviewChatProjectId: projectOverviewId(current),
      currentChatId: s.currentChatId,
      setCurrentChatId: s.setCurrentChatId,
      toolResultPanel: s.toolResultPanel,
      setToolResultPanel: s.setToolResultPanel,
      // Treat a chat as non-empty while its messages are still loading from the
      // backend (backendSessionIds has the ID but messages array is empty).
      // This prevents the homepage / recommend-banner from flashing when switching
      // between history items. Once the load completed (loadedMsgIds) an empty
      // chat is genuinely empty — show the normal empty state, not the skeleton.
      isChatLoadingFromBackend: (!current || current.messages.length === 0)
        && s.backendSessionIds.has(s.currentChatId)
        && !s.loadedMsgIds.has(s.currentChatId),
    };
  }));
  const panel = usePanel();
  const chatSurface = isConversationPath();
  const setCatalogPanel = useCatalogStore((s) => s.setPanel);
  const isDesktopShell = useDeploymentModeStore((s) => s.isDesktop);
  const desktopProvisionMode = useDeploymentModeStore((s) => s.provisionMode);
  const canvasOpen = useCanvasStore((s) => s.isOpen);
  const canvasPanelWidth = useCanvasStore((s) => s.panelWidth);
  const canvasFullscreen = useCanvasStore((s) => s.isFullscreen);
  const rightSidebarView = useCanvasStore((s) => s.activeView);
  const closeCanvas = useCanvasStore((s) => s.closeCanvas);
  const openRightSidebar = useCanvasStore((s) => s.openSidebar);
  const openOntologySidebar = useCanvasStore((s) => s.openOntology);
  const automationActiveGroup = useAutomationChatStore((s) => s.activeGroup);
  const exitAutomationChat = useAutomationChatStore((s) => s.exitAutomationChat);
  const isCE = useEditionStore((s) => s.edition === 'ce');

  const { closeMobileSidebar, openMobileSidebar, authUserId: bootstrapUserId } = useAppBootstrap(chatSurface);

  const overviewProjectId = chatSurface ? overviewChatProjectId : undefined;
  useProjectResources(overviewProjectId);
  const handleRightSidebarToggle = () => {
    const chat = useChatStore.getState().store.chats[currentChatId];
    const latestOntologyMessage = [...(chat?.messages || [])]
      .reverse()
      .find((message) => Boolean(message.ontologyGovernance));
    if (canvasOpen) {
      closeCanvas();
      return;
    }
    if (rightSidebarView !== 'empty') {
      openRightSidebar();
      return;
    }
    if (latestOntologyMessage) {
      openOntologySidebar({ chatId: currentChatId, messageUid: latestOntologyMessage.uid });
      return;
    }
    openRightSidebar();
  };
  // Name of the project the current chat belongs to (for the "project name / title"
  // breadcrumb in the chat header). Prefer the projectName cached on the chat; sessions
  // fetched from the backend only carry projectId, so fall back to looking the name up
  // in the project list.
  const projectList = useProjectStore((s) => s.list);
  const chatProjectName = chatProjectId
    ? (cachedProjectName || projectList.find((p) => p.project_id === chatProjectId)?.name || '')
    : '';
  const isEmptyChat = !hasMessages && !isChatLoadingFromBackend;
  // ChatArea only mounts the scrollable list once a message exists; the scroll effects
  // below must re-run when this flips so they attach to the new DOM (e.g. entering an
  // automation run chat before its messages have loaded).

  const { inputRef, fileInputRef, chatListRef, messagesEndRef, handleContentRef, userScrolledUpRef } = useChatViewport(currentChatId, hasMessages, chatSurface);

  // ── Initialization hook (auth, sessions, catalog, etc.) ──
  const { effectiveApiUrl, refreshCatalog } = useChatInit();

  // ── Chat actions hook ──
  const {
    newChat, deleteChat,
    toggleChatPinned, toggleChatFavorite,
    startRenameChat, commitRenameChat,
    exportChatRecord,
    createChatShare,
    generateSummary,
    setPanelSafe,
  } = useChatActions(effectiveApiUrl);

  // ── Streaming hook ──
  // The streaming API is chat-id explicit. The main pane binds it to the current chat below;
  // a side chat binds the same API to its own id (ChatStreamingContext, see App.tsx).
  const streaming = useStreaming(effectiveApiUrl, generateSummary);
  const { send: rawSend, activateQueuedMessage, discardQueuedMessage, handleFileSelect, removeFile, resumeRunIfAny, continueLoop } = streaming;
  const abort = useCallback((chatId?: string) => streaming.abort(chatId || useChatStore.getState().currentChatId),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [streaming.abort]);
  const regenerate = (messageIndex: number) => streaming.regenerate(useChatStore.getState().currentChatId, messageIndex);
  const editAndResend = (messageIndex: number, newContent: string) =>
    streaming.editAndResend(useChatStore.getState().currentChatId, messageIndex, newContent);

  // Codex-style stop shortcut: Escape only targets the chat currently visible
  // in this tab. Popup/menu handlers can preventDefault first and retain their
  // normal close behavior without accidentally cancelling the run.
  useEffect(() => {
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented || isImeKey(event)) return;
      if (!isConversationPath()) return;
      const state = useChatStore.getState();
      // Escape belongs to the conversation the focus is in: inside a side chat it stops
      // that side chat's run, never the main one beside it.
      const target = event.target instanceof Element ? event.target : null;
      const sideChatId = target?.closest<HTMLElement>('.jx-sideChat[data-chat-id]')?.dataset.chatId;
      const chatId = sideChatId || (target?.closest('.jx-canvasPanelSlot') ? '' : state.currentChatId);
      if (!chatId || !state.sendingChatIds.has(chatId)) return;
      event.preventDefault();
      abort(chatId);
    };
    window.addEventListener('keydown', handleEscape);
    return () => window.removeEventListener('keydown', handleEscape);
  }, [abort]);

  useProjectListBootstrap(authUserId);

  useChatRecovery(currentChatId, resumeRunIfAny);
  useSideChatHydration(currentChatId);

  // A user-initiated send (Enter in the composer / clicking a follow-up question) is treated
  // as an explicit "take me to the bottom" intent: reset the scrolled-up flag so the
  // ResizeObserver below auto-scrolls to the bottom once the new message expands the list.
  const send = useCallback((text?: string) => {
    userScrolledUpRef.current = false;
    return rawSend({ chatId: useChatStore.getState().currentChatId, directMessage: text });
  }, [rawSend, userScrolledUpRef]);

  // 编辑重发同样是显式"带我去底部"的意图（点击编辑区按钮会被下面的捕获监听
  // 预置为脱离跟随，这里在真正发送时复位，恢复流式跟随）。
  const editAndResendFollow = (messageIndex: number, newContent: string) => {
    userScrolledUpRef.current = false;
    return editAndResend(messageIndex, newContent);
  };

  useChatSearch();

  // ── Sidebar handlers ──
  const handleSelectChat = (id: string) => {
    // Automation virtual entries are handled by Sidebar via automationChatStore
    // — but if the user clicks a *normal* chat while in automation mode, exit first.
    if (!id.startsWith('automation:') && automationActiveGroup) {
      exitAutomationChat();
    }
    setCurrentChatId(id);
    setToolResultPanel(null);
    closeMobileSidebar();
  };

  const handleSelectSearchResult = (item: SearchResultItem) => {
    if (automationActiveGroup) exitAutomationChat();
    useChatStore.getState().updateStore((prev) => {
      if (prev.chats[item.id]) return prev;
      return {
        chats: {
          ...prev.chats,
          [item.id]: {
            ...item,
            id: item.id,
            title: item.title || t('新对话'),
            createdAt: item.createdAt,
            updatedAt: item.updatedAt,
            messages: [],
            favorite: item.favorite,
            pinned: item.pinned,
          },
        },
        order: [item.id, ...prev.order.filter((x) => x !== item.id)],
      };
    });
    setCurrentChatId(item.id);
    setToolResultPanel(null);
    closeMobileSidebar();
  };

  const handleSetPanel = (p: PanelKey, sub?: string) => {
    setPanelSafe(p, sub);
    closeMobileSidebar();
  };

  const handleNewChat = () => {
    newChat(inputRef);
    closeMobileSidebar();
  };

  const handleNewProjectChat = (projectId: string, projectName: string) => {
    useChatStore.getState().newChat({ projectId, projectName });
    useChatStore.getState().setToolResultPanel(null);
    useAutomationChatStore.getState().exitAutomationChat();
    closeMobileSidebar();
  };

  const openFolderProjectRef = useRef(handleNewProjectChat);
  useEffect(() => { openFolderProjectRef.current = handleNewProjectChat; });
  useEffect(() => {
    if (!isDesktopShell || !bootstrapUserId ||
      !['dual', 'local_only'].includes(desktopProvisionMode)) return;
    const stop = listenForFolderProjects(window, (project) => {
      openFolderProjectRef.current(project.project_id, project.name);
      void useProjectStore.getState().fetchProjects();
    }, (error) => {
      message.error(t('新建本地项目失败') + '：' + (error instanceof Error ? error.message : String(error)));
    }, () => JSON.stringify([
      useChatStore.getState().currentChatId,
      panelFromPath(),
      useProjectStore.getState().currentProjectId,
    ]));
    const pending = sessionStorage.getItem(PENDING_PROJECT_FOLDER_KEY);
    if (pending) {
      sessionStorage.removeItem(PENDING_PROJECT_FOLDER_KEY);
      window.dispatchEvent(new CustomEvent(DESKTOP_OPEN_PROJECT_FOLDER_EVENT, { detail: pending, cancelable: true }));
    }
    return stop;
  }, [isDesktopShell, desktopProvisionMode, bootstrapUserId]);

  // ── Derived header text (for non-chat panels) ──
  const title = panelTitles[panel as string] || brandName;
  const panelSubtitles = pageConfig.navigation.panel_subtitles;
  const hint = panelSubtitles[panel as string] ?? '';

  // 帮助页使用通栏标题，其余模块自带页头。
  // 写成正面枚举而不是逐个 `panel !== 'x'` 的否定链：新增面板默认不显示，不必回来补一行。
  const showHeader = panel === 'docs';
  const showChatHeader = chatSurface && !isEmptyChat;
  return {
    handleNewChat,
    handleNewProjectChat,
    deleteChat,
    toggleChatPinned,
    toggleChatFavorite,
    startRenameChat,
    commitRenameChat,
    exportChatRecord,
    handleSelectChat,
    handleSetPanel,
    siderCollapsed,
    setSiderCollapsed,
    handleSelectSearchResult,
    canvasFullscreen,
    canvasPanelWidth,
    canvasOpen,
    chatSurface,
    showChatHeader,
    openMobileSidebar,
    isEmptyChat,
    handleRightSidebarToggle,
    showHeader,
    title,
    hint,
    chatProjectName,
    handleContentRef,
    panel,
    send,
    abort,
    streaming,
    activateQueuedMessage,
    discardQueuedMessage,
    continueLoop,
    createChatShare,
    handleFileSelect,
    removeFile,
    regenerate,
    editAndResendFollow,
    inputRef,
    fileInputRef,
    chatListRef,
    messagesEndRef,
    overviewProjectId,
    setCatalogPanel,
    toolResultPanel,
    isCE,
    automationActiveGroup,
    rightSidebarView,
    detailModal,
    setDetailModal,
    refreshCatalog,
  };
}

function useTaskReminderScope() {
  const userId = useAuthStore((s) => s.authUser?.user_id), checking = useAuthStore((s) => s.authChecking);
  const server = useDeploymentModeStore((s) => s.serverBase), mode = useDeploymentModeStore((s) => s.provisionMode);
  useEffect(() => {
    useTaskNotificationStore.getState().hydrate(!checking && userId ? JSON.stringify([server || getApiUrl(), mode, userId]) : '');
  }, [userId, checking, server, mode]);
}

function useProjectResources(projectId: string | undefined) {
  const userId = useAuthStore((s) => s.authUser?.user_id);
  useEffect(() => {
    const projects = useProjectStore.getState();
    if (!projectId || !userId) { projects.closeCurrentProject(); return; }
    void projects.reloadProject(projectId);
    return () => projects.closeCurrentProject();
  }, [projectId, userId]);
}
