import { useEffect, useRef } from 'react';
import { useLocation } from 'react-router';
import { usePanel } from '../routing/usePanel';
import { useAuthStore, useChatStore, useEditionStore, useModelCapabilitiesStore, useUIStore } from '../stores';
import { useAutomationChatStore } from '../stores/automationChatStore';
import { useAutomationStore } from '../stores/automationStore';
import { useCanvasStore } from '../stores/canvasStore';
import { useLocalReadyGeneration, useOnLocalPlaneReady } from '../stores/localReadyHub';
import { useRunMonitorOpenByDefault, useRunMonitorStore } from '../stores/runMonitorStore';
import { useAutomationConversations } from './useAutomationConversations';
import { usePageConfigAll } from './usePageConfig';
import { usePolling } from './usePolling';
import { resolveDocumentFavicon, useDocumentFavicon } from './useDocumentFavicon';
import { isImeKey } from '../utils/ime';
export function useAppBootstrap(chatSurface: boolean) {
  const { pathname } = useLocation();
  const pageConfig = usePageConfigAll();
  const panel = usePanel();
  const authUserId = useAuthStore(s => s.authUser?.user_id || '');
  const authChecking = useAuthStore(s => s.authChecking);
  const setSiderCollapsed = useUIStore(s => s.setSiderCollapsed);
  const openSearchModal = useUIStore(s => s.openSearchModal);
  const resetRightSidebar = useCanvasStore(s => s.resetSidebar);
  const currentChatId = useChatStore(s => s.currentChatId);
  // Mobile uses the full sidebar as an off-canvas drawer. Remember the desktop
  // rail state while entering mobile so resizing back does not unexpectedly
  // change the user's desktop preference.
  const wasMobileViewportRef = useRef(false);
  const desktopSiderCollapsedRef = useRef(false);
  useEffect(() => {
    const media = window.matchMedia('(max-width: 960px)');
    const syncSidebarForViewport = () => {
      if (media.matches && !wasMobileViewportRef.current) {
        desktopSiderCollapsedRef.current = useUIStore.getState().siderCollapsed;
        setSiderCollapsed(true);
      } else if (!media.matches && wasMobileViewportRef.current) {
        setSiderCollapsed(desktopSiderCollapsedRef.current);
      }
      wasMobileViewportRef.current = media.matches;
    };
    syncSidebarForViewport();
    media.addEventListener('change', syncSidebarForViewport);
    return () => media.removeEventListener('change', syncSidebarForViewport);
  }, [setSiderCollapsed]);

  useEffect(() => {
    if (window.matchMedia('(max-width: 960px)').matches) setSiderCollapsed(true);
  }, [pathname, setSiderCollapsed]);

  const closeMobileSidebar = () => {
    if (window.matchMedia('(max-width: 960px)').matches) {
      setSiderCollapsed(true);
    }
  };

  const openMobileSidebar = () => {
    if (window.matchMedia('(max-width: 960px)').matches) {
      setSiderCollapsed(false);
    }
  };

  // Dynamically apply page title + favicon from config
  useEffect(() => {
    const pt = pageConfig.branding.page_title;
    if (pt && typeof document !== 'undefined') document.title = pt;
  }, [pageConfig.branding.page_title]);

  useDocumentFavicon(resolveDocumentFavicon(pageConfig, false));

  // Fetch main-model capabilities at startup (decides whether the dropdown shows "Thinking: high/max")
  const fetchCapabilities = useModelCapabilitiesStore((s) => s.fetchCapabilities);
  useEffect(() => {
    if (authChecking || !authUserId) return;
    void fetchCapabilities();
  }, [fetchCapabilities, authChecking, authUserId]);

  // Fetch edition capabilities at startup; CE has no extension entries.
  const fetchEdition = useEditionStore((s) => s.fetchEdition);
  useEffect(() => {
    void fetchEdition();
  }, [fetchEdition]);

  // Refresh tasks periodically so newly completed runs appear without reloading the page.
  // The 定时任务 badge itself follows the run reminders (useAutomationUnreadCount), so
  // outside the automation module a slow poll is enough; the module itself polls faster.
  const fetchTasks = useAutomationStore(s => s.fetchTasks);
  const localReadyGeneration = useLocalReadyGeneration();
  const automationOpen = panel === 'automation';
  useAutomationConversations(authUserId, automationOpen, localReadyGeneration);
  useEffect(() => {
    useAutomationStore.getState().reset();
    useAutomationChatStore.getState().exitAutomationChat();
  }, [authUserId]);
  useEffect(() => {
    if (authUserId) void fetchTasks();
  }, [authUserId, fetchTasks]);
  // The local plane came up: fetch only this device's tasks (rising edge, debounced).
  useOnLocalPlaneReady('local', () => useAutomationStore.getState().refreshLocalTasks(), !!authUserId);
  // Paused while the tab is hidden; refreshed once when it becomes visible again.
  usePolling(() => fetchTasks({ background: true }), {
    interval: automationOpen ? 60_000 : 300_000,
    enabled: !!authUserId,
  });

  // Right-side content belongs to the current main panel/chat. Clear it when
  // context changes so a file or ontology result never leaks into another chat.
  useEffect(() => {
    resetRightSidebar();
  }, [panel, currentChatId, resetRightSidebar]);

  // The run monitor rail starts each chat from the page setting (the user's own, else Config's
  // 会话设置); a manual toggle lasts until the chat or that default changes.
  const runMonitorDefault = useRunMonitorOpenByDefault();
  useEffect(() => {
    useRunMonitorStore.getState().resetForChat();
  }, [currentChatId, runMonitorDefault]);

  useEffect(() => {
    if (!chatSurface) useChatStore.getState().setLoopMode(false);
  }, [chatSurface]);

  // Global ⌘K / Ctrl+K → open the search modal.
  // Defenses: skip while IME is composing, on key auto-repeat, when focus is inside
  // contenteditable / a code editor (editors like Monaco use ⌘K themselves), and while the
  // sidebar is inline-renaming (prevents ⌘K stealing focus so onBlur mistakenly saves a
  // half-deleted title).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey)) return;
      if (e.key !== 'k' && e.key !== 'K') return;
      if (e.repeat) return;
      if (isImeKey(e)) return;

      const target = e.target as HTMLElement | null;
      // Embedded rich-text/code editors (Monaco, CodeMirror, TipTap, etc.) usually use contenteditable
      if (target?.isContentEditable) return;
      // Don't steal focus while the sidebar is renaming (the rename Input's onBlur commits the current edit, which may be an empty string)
      if (useUIStore.getState().editingChatId) return;

      e.preventDefault();
      openSearchModal();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [openSearchModal]);

  return { closeMobileSidebar, openMobileSidebar, authUserId };
}
