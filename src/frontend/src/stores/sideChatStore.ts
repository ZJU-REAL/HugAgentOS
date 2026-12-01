import { create } from 'zustand';
import { message } from 'antd';
import { t } from '../i18n';
import { deleteSession, isLocalChat, registerLocalChat } from '../api';
import { createSideChat, listSideChats, type SideChat } from '../api/sideChats';
import type { ChatItem, QuotedFollowUp } from '../types';
import { validateQuote } from '../utils/quotedFollowUp';
import { isSideChat } from '../utils/sideChat';
import { wasChatDeletedThisSession } from '../storage';
import { useCanvasStore, sideChatTabId } from './canvasStore';
import { useChatStore } from './chatStore';
import { chatDraftKey, readComposer, useComposerStore } from './composerStore';

export interface SideChatGroup {
  items: SideChat[];
  loaded: boolean;
}

interface SideChatState {
  userId: string | null;
  /** Side chats per parent chat id, newest first. */
  byParent: Record<string, SideChatGroup>;
  /** Parents with a create request in flight (double-click guard). */
  opening: Record<string, boolean>;
  /** Ask about `quote` in a new side chat of `parentId`, then show it in the right sidebar.
   *  A null quote opens a blank side chat (the canvas new-tab page), anchored at the latest answer. */
  open: (parentId: string, anchorMessageId: string | undefined, quote: QuotedFollowUp | null) => Promise<SideChat | null>;
  /** Show an existing side chat again (opens the canvas on its tab). */
  reopen: (sideId: string) => void;
  /** Load a parent's side chats from the server. */
  hydrate: (parentId: string) => Promise<void>;
  /** Delete a side chat on the server and everywhere locally (closes its tab). */
  remove: (sideId: string) => Promise<boolean>;
  resetForUser: (userId: string | null) => void;
}

// Stable request ids for uncertain retries (same pattern as useChatFork): a retry after a
// lost response returns the side chat already created instead of making a second one.
const retryIds = new Map<string, string>();

function newRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (value) => value.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function requestIdFor(key: string): string {
  const prior = retryIds.get(key);
  if (prior) return prior;
  if (retryIds.size >= 100) retryIds.delete(retryIds.keys().next().value!);
  const id = newRequestId();
  retryIds.set(key, id);
  return id;
}

const timeOf = (value: string | null | undefined) => {
  const ms = value ? Date.parse(value) : NaN;
  return Number.isFinite(ms) ? ms : Date.now();
};

const sortNewest = (items: SideChat[]) =>
  [...items].sort((a, b) => timeOf(b.last_message_at || b.updated_at) - timeOf(a.last_message_at || a.updated_at));

/** The parent a side chat belongs to, from the loaded groups. */
export function findSideChat(sideId: string): SideChat | undefined {
  for (const group of Object.values(useSideChatStore.getState().byParent)) {
    const hit = group.items.find((item) => item.chat_id === sideId);
    if (hit) return hit;
  }
  return undefined;
}

/**
 * Make the side chat a `ChatItem` in chatStore so streaming, history loading and recovery
 * work exactly as for any chat. It inherits the parent's execution target and project so
 * its requests route to the same backend; it never enters the sidebar order.
 */
function seedChatItem(side: SideChat) {
  const chats = useChatStore.getState();
  const parent = chats.store.chats[side.parent_chat_id];
  if (isLocalChat(side.parent_chat_id)) registerLocalChat(side.chat_id);
  chats.updateStore((prev) => {
    const existing = prev.chats[side.chat_id];
    const item: ChatItem = {
      ...(existing ?? {
        id: side.chat_id,
        createdAt: timeOf(side.created_at),
        messages: [],
        favorite: false,
        pinned: false,
      }),
      id: side.chat_id,
      title: side.title || existing?.title || t('侧边对话'),
      titleManuallySet: true,
      updatedAt: Math.max(existing?.updatedAt ?? 0, timeOf(side.updated_at)),
      ...(parent?.projectId ? { projectId: parent.projectId, projectName: parent.projectName } : {}),
      ...(parent?.runTarget ? { runTarget: parent.runTarget } : {}),
      // The server copies the parent's mode and effort at creation; start from the same.
      ...(!existing?.modeSlug && parent?.modeSlug ? { modeSlug: parent.modeSlug } : {}),
      ...(!existing?.thinkingEffort && parent?.thinkingEffort ? { thinkingEffort: parent.thinkingEffort } : {}),
      planModeActive: false,
      workflowModeActive: false,
    };
    return { ...prev, chats: { ...prev.chats, [side.chat_id]: item } };
  });
  chats.addBackendSessionId(side.chat_id);
}

function openTab(side: SideChat) {
  useCanvasStore.getState().openSideChat({ chatId: side.chat_id, parentChatId: side.parent_chat_id });
}

function upsert(groups: Record<string, SideChatGroup>, side: SideChat): Record<string, SideChatGroup> {
  const group = groups[side.parent_chat_id] ?? { items: [], loaded: false };
  const items = sortNewest([side, ...group.items.filter((item) => item.chat_id !== side.chat_id)]);
  return { ...groups, [side.parent_chat_id]: { ...group, items } };
}

let hydrateEpoch = 0;
const hydrating = new Map<string, Promise<void>>();

export const useSideChatStore = create<SideChatState>((set, get) => ({
  userId: null,
  byParent: {},
  opening: {},

  open: async (parentId, anchorMessageId, quote) => {
    if (!parentId || isSideChat(parentId) || (quote && !validateQuote(quote))) return null;
    if (get().opening[parentId]) return null;
    const owner = get().userId;
    // A selection retried after an uncertain failure is the same side chat; every blank one is new.
    const key = JSON.stringify([parentId, anchorMessageId ?? '', quote ? quote.text : `blank:${Date.now()}`]);
    set((s) => ({ opening: { ...s.opening, [parentId]: true } }));
    try {
      const side = await createSideChat(parentId, { requestId: requestIdFor(key), anchorMessageId, quote });
      retryIds.delete(key);
      if (get().userId !== owner) return null;
      set((s) => ({ byParent: upsert(s.byParent, side) }));
      seedChatItem(side);
      // The backend keeps the quote on the record but not in the side chat's history: the
      // first turn carries it as quoted_follow_up, so it starts in the side composer's draft.
      if (quote && !useChatStore.getState().store.chats[side.chat_id]?.messages.length) {
        const key = chatDraftKey(side.chat_id);
        useComposerStore.getState().ensure(key);
        const draft = readComposer(key);
        if (!draft.quotedFollowUp) draft.setQuotedFollowUp(side.quote.text ? side.quote : quote);
      }
      // The user may have switched chats while the request was in flight: the side chat is
      // kept (it shows on the parent's run monitor), but never opens over another chat.
      if (useChatStore.getState().currentChatId === parentId) openTab(side);
      return side;
    } catch (error) {
      message.error(t('无法打开侧边对话：{reason}', { reason: error instanceof Error ? error.message : String(error) }));
      return null;
    } finally {
      set((s) => {
        const opening = { ...s.opening };
        delete opening[parentId];
        return { opening };
      });
    }
  },

  reopen: (sideId) => {
    const side = findSideChat(sideId);
    if (!side) return;
    seedChatItem(side);
    openTab(side);
  },

  hydrate: (parentId) => {
    if (!parentId || isSideChat(parentId)) return Promise.resolve();
    const pending = hydrating.get(parentId);
    if (pending) return pending;
    const epoch = hydrateEpoch;
    const task = listSideChats(parentId)
      .then((items) => {
        if (epoch !== hydrateEpoch) return;
        set((s) => {
          const prior = s.byParent[parentId]?.items ?? [];
          // Keep a just-created side chat the list response may predate.
          const fresh = new Set(items.map((item) => item.chat_id));
          const kept = prior.filter((item) => !fresh.has(item.chat_id) && Date.now() - timeOf(item.created_at) < 10_000);
          return { byParent: { ...s.byParent, [parentId]: { items: sortNewest([...items, ...kept]), loaded: true } } };
        });
        // Keep the chatStore records' titles in step for any side chat already open.
        const chats = useChatStore.getState().store.chats;
        for (const item of items) if (chats[item.chat_id]) seedChatItem(item);
      })
      .catch(() => {
        // An unavailable list leaves the rail card hidden; the next visit retries.
        if (epoch !== hydrateEpoch) return;
        set((s) => ({ byParent: { ...s.byParent, [parentId]: { items: s.byParent[parentId]?.items ?? [], loaded: true } } }));
      })
      .finally(() => { hydrating.delete(parentId); });
    hydrating.set(parentId, task);
    return task;
  },

  remove: async (sideId) => {
    const side = findSideChat(sideId);
    // A side chat listed but never opened here has no route record yet: it lives where its parent does.
    if (side?.parent_chat_id && isLocalChat(side.parent_chat_id)) registerLocalChat(sideId);
    try {
      await deleteSession(sideId);
    } catch (error) {
      message.error(t('删除侧边对话失败：{reason}', { reason: error instanceof Error ? error.message : String(error) }));
      return false;
    }
    const canvas = useCanvasStore.getState();
    const tabId = sideChatTabId(sideId);
    if (canvas.tabs.some((tab) => tab.id === tabId)) canvas.closeTab(tabId);
    if (useChatStore.getState().store.chats[sideId]) useChatStore.getState().deleteChat(sideId);
    set((s) => {
      const parentId = side?.parent_chat_id;
      if (!parentId || !s.byParent[parentId]) return s;
      const group = s.byParent[parentId];
      return { byParent: { ...s.byParent, [parentId]: { ...group, items: group.items.filter((item) => item.chat_id !== sideId) } } };
    });
    return true;
  },

  resetForUser: (userId) => {
    if (get().userId === userId) return;
    hydrateEpoch += 1;
    hydrating.clear();
    retryIds.clear();
    set({ userId, byParent: {}, opening: {} });
  },
}));

// Per-user state, like the other stores: a new account starts empty.
useSideChatStore.getState().resetForUser(useChatStore.getState().currentUserId);
useChatStore.subscribe((state, previous) => {
  if (state.currentUserId !== previous.currentUserId) useSideChatStore.getState().resetForUser(state.currentUserId);
  // A deleted parent takes its side chats with it on the server: drop their records,
  // tabs and list here too, so none lingers as a ghost entry that 404s.
  const removedParents = Object.keys(useSideChatStore.getState().byParent)
    .filter((id) => previous.store.chats[id] && !state.store.chats[id] && wasChatDeletedThisSession(id));
  if (removedParents.length) queueMicrotask(() => dropSideChatsOf(removedParents));
  // A side chat turn just ended here: refresh its parent's list (message count, last active).
  for (const id of previous.sendingChatIds) {
    if (!isSideChat(id) || state.sendingChatIds.has(id)) continue;
    const parent = findSideChat(id)?.parent_chat_id;
    if (parent) void useSideChatStore.getState().hydrate(parent);
  }
});

function dropSideChatsOf(parentIds: string[]) {
  const sides = useSideChatStore.getState();
  const ids = parentIds.flatMap((parentId) => (sides.byParent[parentId]?.items ?? []).map((item) => item.chat_id));
  const canvas = useCanvasStore.getState();
  for (const id of ids) {
    if (canvas.tabs.some((tab) => tab.id === sideChatTabId(id))) canvas.closeTab(sideChatTabId(id));
    if (useChatStore.getState().store.chats[id]) useChatStore.getState().deleteChat(id);
  }
  useSideChatStore.setState((s) => {
    const byParent = { ...s.byParent };
    for (const parentId of parentIds) delete byParent[parentId];
    return { byParent };
  });
}
