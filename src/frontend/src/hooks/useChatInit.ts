import { useChatResourceRecovery } from './useChatResourceRecovery';
import { useEffect } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { authFetch,checkSession,isHybridDual } from '../api';
import { usePanel } from '../routing/usePanel';
import { newDraftChatId } from '../storage';
import { isLocalDraftChat,useAuthStore,useAutomationChatStore,useCatalogStore,useChatStore,useSettingsStore,useSidebarOrderStore,useUIStore } from '../stores';
import { bootAppAuth } from '../stores/authStore';
import { useDeploymentModeStore } from '../stores/deploymentModeStore';
import type { ChatItem,UpdateEntry } from '../types';
import { isUnsavedChat, preservedChatsOnRebuild } from '../utils/sessionRebuild';
import { getOpeningChatDetail } from './openingChat';
import { fetchFirstSessions } from './sessionPages';
import { inflightMsgLoads, msgLoadRetryCounts, reloadChatHistory, startHistoryPage } from './chatHistoryLoader';
import { isLocalSidebarChat,mergeLocalSessions,sessionToChatItem } from './chatSessionMapping';
import { API_BASE } from '../utils/apiBase';
import { subscribeChatStatusPoll } from './chatStatusPoll';
import { MSG_LOAD_MAX_RETRIES } from '../constants/chat';

export { ensureFullMessages,loadOlderMessages,reloadChatHistory } from './chatHistoryLoader';
export { parseHistoryMessage } from './chatHistoryMessage';
const effectiveApiUrl = API_BASE;

export function useChatInit() {
  const { authUser, authExpiredUrl, authChecking } = useAuthStore(useShallow((s) => ({
    authUser: s.authUser, authExpiredUrl: s.authExpiredUrl, authChecking: s.authChecking,
  })));
  const loadMemorySettings = useSettingsStore((s) => s.loadMemorySettings);
  const loadOntologySettings = useSettingsStore((s) => s.loadOntologySettings);
  const setFeatureUpdates = useUIStore((s) => s.setFeatureUpdates);
  const {
    updateStore, adoptChatFromUrl, setChatsLoading, setToolDisplayNames,
    addBackendSessionId, clearBackendSessionIds,
    clearLoadedMsgIds,
    currentChatId, sessionLoadEpoch, bumpSessionLoadEpoch,
    hydrateForUser,
  } = useChatStore(useShallow((s) => ({
    updateStore: s.updateStore, adoptChatFromUrl: s.adoptChatFromUrl, setChatsLoading: s.setChatsLoading,
    setToolDisplayNames: s.setToolDisplayNames, addBackendSessionId: s.addBackendSessionId,
    clearBackendSessionIds: s.clearBackendSessionIds, clearLoadedMsgIds: s.clearLoadedMsgIds,
    currentChatId: s.currentChatId, sessionLoadEpoch: s.sessionLoadEpoch, bumpSessionLoadEpoch: s.bumpSessionLoadEpoch,
    hydrateForUser: s.hydrateForUser,
  })));
  const fetchCatalog = useCatalogStore((state) => state.fetchCatalog);
  const panel = usePanel();

  // Auth initialization (normally already started by main.tsx before the first render)
  useEffect(() => { void bootAppAuth(); }, []);

  useEffect(() => {
    if (!authUser) return;
    loadMemorySettings();
    loadOntologySettings();
  }, [authUser]);

  useEffect(() => {
    if (!authUser) return;
    let lastCheck = Date.now();
    const SESSION_CHECK_INTERVAL = 30_000;
    let checking = false;

    const onInteraction = async () => {
      if (authExpiredUrl) return;
      const now = Date.now();
      if (now - lastCheck < SESSION_CHECK_INTERVAL) return;
      if (checking) return;
      checking = true;
      lastCheck = now;
      try {
        // Refresh capability bits while renewing: after an admin changes user/team/role permissions, an already-logged-in user
        // syncs within ~30s without re-logging in (only written back when there's an actual change, to avoid needless re-renders).
        const fresh = await checkSession();
        const cur = useAuthStore.getState().authUser;
        if (fresh && cur && JSON.stringify(fresh) !== JSON.stringify(cur)) {
          useAuthStore.getState().setAuthUser(fresh);
        }
      } catch { /* session invalidation is handled by the global 401 handler */ } finally { checking = false; }
    };

    document.addEventListener('click', onInteraction, { capture: true });
    document.addEventListener('keydown', onInteraction, { capture: true });
    return () => {
      document.removeEventListener('click', onInteraction, { capture: true });
      document.removeEventListener('keydown', onInteraction, { capture: true });
    };
  }, [authUser, authExpiredUrl]);

  useEffect(() => {
    if (authChecking || !authUser) return;
    if (panel !== 'docs') return;
    authFetch(`${effectiveApiUrl}/v1/content/docs`)
      .then(r => r.json())
      .then(data => {
        if (Array.isArray(data?.data?.updates)) setFeatureUpdates(data.data.updates as UpdateEntry[]);
      })
      .catch(() => {});
  }, [panel, authChecking, authUser, setFeatureUpdates]);

  // 能力目录只有 catalogStore.fetchCatalog 一个取法。
  useEffect(() => {
    if (authChecking || !authUser) return;
    void fetchCatalog();
  }, [effectiveApiUrl, authUser, authChecking, fetchCatalog]);

  useEffect(() => {
    if (authChecking || !authUser) return;
    authFetch(`${effectiveApiUrl}/v1/config/tool-names`)
      .then(r => r.ok ? r.json() : null)
      .then(data => {
        if (data && typeof data.tools === 'object') {
          setToolDisplayNames({ ...data.tools, ...(data.servers || {}) });
        }
      })
      .catch(() => {});
  }, [effectiveApiUrl, authChecking, authUser]);

  // Load chat sessions from backend
  // Use authUser?.user_id (not the full authUser object) so that updating only
  // the avatar URL does not trigger a re-fetch and panel navigation.
  const authUserId = authUser?.user_id ?? null;
  const localReady = useDeploymentModeStore((s) => s.localReady);
  useEffect(() => {
    if (authChecking || !authUserId) return;
    if (!effectiveApiUrl) return;
    // Switch the chat store into this user's context BEFORE we read its
    // snapshot — without this, the snapshot would be either empty (initial
    // boot) or, worse, the previous user's data still in memory after a
    // login swap.
    hydrateForUser(authUserId);
    useAutomationChatStore.getState().hydrateForUser(authUserId);
    // 侧边栏手动拖拽顺序：本地秒开 + 异步拉服务端顺序（见 sidebarOrderStore）
    useSidebarOrderStore.getState().hydrateForUser(authUserId);
    const localSnapshot = useChatStore.getState().store;
    clearBackendSessionIds();
    clearLoadedMsgIds();

    let cancelled = false;

    const fetchSessions = async () => {
      setChatsLoading(true);
      try {
        const items = await fetchFirstSessions();
        if (!items || cancelled) return;
        // 云端会话先上屏；双模式下本机会话由下面的就绪效应并入，不让侧边栏等本机启动。
        const chats: Record<string, ChatItem> = {};
        const order: string[] = [];

        for (const s of items) {
          const id: string = s.chat_id;
          chats[id] = sessionToChatItem(s, localSnapshot.chats[id]);
          order.push(id);
          addBackendSessionId(id);
        }

        if (!cancelled) {
          const prevChatId = useChatStore.getState().currentChatId;

          updateStore((prev) => {
            // Session fetches are asynchronous. Preserve the freshest explicit composer choice
            // from the live store as well as the startup snapshot, so a click made while this
            // request was in flight cannot be overwritten by the server response.
            const mergedServerChats: Record<string, ChatItem> = {};
            for (const [id, serverChat] of Object.entries(chats)) {
              const active = prev.chats[id]?.planModeActive;
              mergedServerChats[id] = {
                ...serverChat,
                ...(typeof active === 'boolean' ? { planModeActive: active } : {}),
              };
            }
            // 保留判定看**来源**（见 utils/sessionRebuild）：本机会话不在云端名单里
            // 是天经地义的，不能当成它已过期。
            const kept = preservedChatsOnRebuild(
              new Set(Object.keys(mergedServerChats)),
              prev,
              localSnapshot,
              isLocalSidebarChat,
            );
            const preserved = kept.chats;
            const preservedOrder = kept.order;
            // A pending server list must not erase a newly selected execution target.
            const currentId = useChatStore.getState().currentChatId;
            const draft = prev.chats[currentId];
            if (draft && !mergedServerChats[currentId] && !preserved[currentId]) {
              preserved[currentId] = draft;
              if (draft.messages.length > 0) preservedOrder.unshift(currentId);
            }
            return {
              chats: { ...mergedServerChats, ...preserved },
              order: [...order, ...preservedOrder],
            };
          });

          const allChats = { ...chats };
          // 恢复目标就是地址栏指的那段会话；后端没有（正在流式输出首条消息、本地会话还没并进来）也保留
          // 同一 id。用 adopt 而不是 setCurrentChatId：会话列表尚未合并完时再写地址，会把它误判成草稿退回首页。
          const targetChatId = prevChatId || newDraftChatId(authUserId);
          adoptChatFromUrl(targetChatId);
          // Bump epoch so the lazy-load messages effect re-fires even when
          // currentChatId hasn't changed (e.g. the same chat id is restored from the URL).
          bumpSessionLoadEpoch();

          // Pre-load messages for the target chat BEFORE clearing chatsLoading,
          // so the user never sees the empty home page flash.
          if (
            allChats[targetChatId]
            && !useChatStore.getState().loadedMsgIds.has(targetChatId)
            && !inflightMsgLoads.has(targetChatId)
          ) {
            inflightMsgLoads.add(targetChatId);
            // Mark "loaded" only when this quick first-page fetch succeeded; on failure re-bump the epoch so
            // the lazy-load effect retries instead of leaving the skeleton up.
            // 只铺第一屏就算"预载完成"——更早的内容由 ChatArea 滚到顶时续拉。
            let preloadComplete = false;
            try {
              preloadComplete = await reloadChatHistory(targetChatId);
            } catch { /* ignore — lazy-load retries via the epoch bump below */ }
            inflightMsgLoads.delete(targetChatId);
            if (!cancelled) {
              if (!preloadComplete) {
                // The lazy-load effect already ran (and skipped) while this
                // preload held the in-flight lock; bump the epoch so it
                // re-fires now that the lock is released.
                bumpSessionLoadEpoch();
              }
            }
          }
        }
      } catch { /* Lazy history loading remains available after a session-list failure. */ } finally {
        if (!cancelled) setChatsLoading(false);
      }
    };

    fetchSessions();
    // 本机那一面和云端并行拉、各自到达即上屏，不让侧边栏等本机启动。本机执行面
    // 这一刻可能还在装（客户端更新后必然如此）——就绪后下面的效应会再并一次。
    if (isHybridDual()) {
      mergeLocalSessions(effectiveApiUrl, () => cancelled)
        .catch(() => { /* 本机执行面暂不可达：就绪效应会重来 */ });
    }

    // 侧边栏「运行中」小圆点：本标签页只知道自己挂着的流，换设备 / 换浏览器登录时
    // 得问一次服务端才知道哪些会话还在跑（非阻塞，失败留给下一次刷新）。
    useChatStore.getState().refreshRemoteRunningChats()
      .catch(() => { /* 灯保持原样，窗口切回来时会再问一次 */ });

    return () => { cancelled = true; };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [effectiveApiUrl, authUserId, authChecking]);

  // 「别处在跑」对账的唯一入口：切回前台立刻问一次，之后按 CHAT_STATUS_POLL_MS 再问，隐藏的标签页
  // 不请求。本标签页收不到别处（另一台设备 / 标签页 / Personal Agent）的事件，灭灯、并入新会话、
  // 接上当前会话被别处起的那一轮（见 useStreaming）都靠这份列表。
  useEffect(() => {
    if (authChecking || !authUserId) return;
    return subscribeChatStatusPoll(() => useChatStore.getState().refreshRemoteRunningChats());
  }, [authUserId, authChecking]);

  // 双模式：本机执行面就绪（可能晚于首屏）后再并一次本机会话。就绪帧意味着壳已经
  // 成功把身份推给本机后端，所以此刻它一定起得来——首屏那次没赶上的，这次补齐。
  useEffect(() => {
    if (authChecking || !authUserId || !isHybridDual() || !localReady) return;
    let cancelled = false;
    mergeLocalSessions(effectiveApiUrl, () => cancelled)
      .catch(() => { /* 下一次侧边栏加载还会两面都问 */ });
    return () => { cancelled = true; };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [effectiveApiUrl, authUserId, authChecking, localReady]);

  // 计划栏还原：真源在服务端（会话 metadata.plan_progress），计划栏本身是内存态，刷新就没，而工作流
  // 模式下一份计划要跨好几轮才走完。本地那份更新（正在跟流）优先，别把实时进度盖回旧快照。
  useEffect(() => {
    const chatId = currentChatId;
    if (!chatId) return;
    const st = useChatStore.getState();
    const persisted = st.store.chats[chatId]?.planProgress;
    if (!persisted) return;
    const live = st.planProgress[chatId];
    if (live && live.updatedAt >= persisted.updatedAt) return;
    st.setPlanProgress(chatId, persisted);
  }, [currentChatId, sessionLoadEpoch]);

  // User identity owns history. Renewed expiry/profile/capability fields must
  // not restart hydration while the same account is streaming a response.
  useEffect(() => {
    if (authChecking || !authUserId) return;
    const chatId = currentChatId;
    const state = useChatStore.getState();
    if (state.loadedMsgIds.has(chatId)) return;
    // Another run (or the startup preload) is already fetching this chat.
    // If that run gets cancelled it re-bumps the epoch, so skipping here
    // never strands the chat.
    if (inflightMsgLoads.has(chatId)) return;

    let cancelled = false;

    // If this chat isn't in the backend session list we fetched on startup,
    // it might be an automation-generated chat or any chat we haven't "seen"
    // before. Try to hydrate its session metadata from GET /v1/chats/{id}
    // before loading messages.
    // If the chat also isn't in the local store (i.e. a brand-new local chat
    // the user hasn't typed into yet), the 404 response short-circuits us.
    const hydrateSessionIfMissing = async (): Promise<boolean> => {
      // No conversation selected yet (boot): `/v1/chats/` would be the list endpoint, not a session.
      if (!chatId) return false;
      if (state.backendSessionIds.has(chatId)) return true;
      // 只在浏览器里存在、还没发过一句话的新对话：服务端必然 404，别去问。
      if (isLocalDraftChat(chatId)) return false;
      // Never saved (nothing in it has a server id): there is no row to look up. A saved chat is read
      // from the database even when the browser still has a copy; the copy may be old and has no tool results.
      if (isUnsavedChat(state.store.chats[chatId])) return false;
      try {
        const s = await getOpeningChatDetail(chatId);
        if (cancelled || !s?.chat_id) return false;
        updateStore(prev => {
          const newChatItem = sessionToChatItem(s, prev.chats[s.chat_id]);
          return {
            ...prev,
            chats: { ...prev.chats, [s.chat_id]: newChatItem },
            order: prev.order.includes(s.chat_id) ? prev.order : [s.chat_id, ...prev.order],
          };
        });
        addBackendSessionId(chatId);
        return true;
      } catch {
        return false;
      }
    };

    // A chat whose session row still has to be looked up: request its first page alongside the
    // lookup (merged only once the row exists, see startHistoryPage) instead of after it.
    const needsLookup = !!chatId && !state.backendSessionIds.has(chatId) && !isLocalDraftChat(chatId)
      && !isUnsavedChat(state.store.chats[chatId]);
    const discardEarlyPage = needsLookup ? startHistoryPage(chatId) : undefined;

    const fetchMessages = async () => {
      const hydrated = await hydrateSessionIfMissing();
      if (!hydrated || cancelled) {
        // Cancelled with the chat still open means this effect ran again for it (the session list
        // arrived): that run takes the page over.
        if (!cancelled || useChatStore.getState().currentChatId !== chatId) discardEarlyPage?.();
        return;
      }
      // Take the in-flight lock; the "loaded" mark is set only once the messages are written. It drives the
      // skeleton-vs-empty UI: marking early would flash the empty home page, and a cancelled / failed load
      // must stay unmarked so the next visit retries.
      inflightMsgLoads.add(chatId);
      let loaded = false;
      try {
        // A non-2xx page (401 blip, 502 during backend restart, 429…) must not
        // leave the chat marked "loaded" — throw so the retry below kicks in.
        if (!(await reloadChatHistory(chatId))) throw new Error('history page failed');
        loaded = true;
        msgLoadRetryCounts.delete(chatId);
      } catch {
        // HTTP/网络失败：有限次自动重试（问题16：历史对话长时间停在骨架屏）。
        // 超过上限后放弃，等用户下次切入该会话再试。
        if (!cancelled) {
          const attempts = (msgLoadRetryCounts.get(chatId) || 0) + 1;
          msgLoadRetryCounts.set(chatId, attempts);
          if (attempts <= MSG_LOAD_MAX_RETRIES) {
            window.setTimeout(() => {
              const st = useChatStore.getState();
              if (st.currentChatId === chatId && !st.loadedMsgIds.has(chatId)) {
                st.bumpSessionLoadEpoch();
              }
            }, 1500 * attempts);
          }
        }
      } finally {
        inflightMsgLoads.delete(chatId);
        // Switch-back race: a navigation back to this chat may have skipped on the in-flight lock, so re-fire
        // the effect now. Only on cancellation — an HTTP failure must not self-retry in a loop.
        if (!loaded && cancelled && useChatStore.getState().currentChatId === chatId) {
          bumpSessionLoadEpoch();
        }
      }
    };

    fetchMessages();
    return () => { cancelled = true; };
  }, [currentChatId, effectiveApiUrl, authUserId, authChecking, sessionLoadEpoch]);

  useChatResourceRecovery(currentChatId, authChecking ? null : authUserId);

  return { effectiveApiUrl };
}
