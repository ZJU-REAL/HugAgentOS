import { create } from 'zustand';
import { authFetch } from '../api';
import { SESSION_PAGE_SIZE } from '../constants/chat';
import { useAuthStore, useChatStore } from '../stores';
import type { ChatItem } from '../types';
import { API_BASE } from '../utils/apiBase';
import { sessionToChatItem } from './chatSessionMapping';

/**
 * The conversation list, read from the database a page at a time: the newest page when the app
 * opens, older ones when the sidebar is scrolled to its end.
 */
interface SessionPages {
  /** Sessions received so far, shown or not (scheduled runs are listed elsewhere). */
  received: number;
  hasMore: boolean;
  loading: boolean;
}

const NO_PAGES: SessionPages = { received: 0, hasMore: false, loading: false };
export const useSessionPages = create<SessionPages>(() => NO_PAGES);

/** Ids the list returned, to work out where the next page starts after deletions. */
let receivedIds = new Set<string>();
let listVersion = 0;

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type SessionRow = any;

async function requestSessions(query: string): Promise<{ rows: SessionRow[]; hasMore: boolean } | null> {
  const response = await authFetch(`${API_BASE}/v1/chats?${query}`);
  if (!response.ok) return null;
  const payload = await response.json();
  return { rows: payload?.data?.items || [], hasMore: !!payload?.data?.pagination?.has_next };
}

/** The newest page, plus every pinned conversation: those stay at the top however old they are. */
export async function fetchFirstSessions(): Promise<SessionRow[] | null> {
  const version = ++listVersion;
  receivedIds = new Set();
  useSessionPages.setState(NO_PAGES);
  const [page, pinned] = await Promise.all([
    requestSessions(`page=1&page_size=${SESSION_PAGE_SIZE}`),
    requestSessions(`page=1&page_size=100&filter=${encodeURIComponent('pinned=true')}`).catch(() => null),
  ]);
  if (!page || version !== listVersion) return null;
  receivedIds = new Set(page.rows.map((row) => row.chat_id));
  useSessionPages.setState({ received: receivedIds.size, hasMore: page.hasMore, loading: false });
  return [...page.rows, ...(pinned?.rows ?? []).filter((row) => !receivedIds.has(row.chat_id))];
}

/** Next page of older conversations. A failed request leaves the list as it is; scrolling asks again. */
export async function loadMoreSessions(): Promise<void> {
  const { hasMore, loading } = useSessionPages.getState();
  if (!hasMore || loading) return;
  const version = listVersion;
  const userId = useAuthStore.getState().authUser?.user_id;
  useSessionPages.setState({ loading: true });
  let next: Partial<SessionPages> = {};
  try {
    // Pages are counted from the newest, so deleting a listed conversation moves the rest up. Starting
    // from what is still there re-reads a few rows instead of skipping some.
    const chats = useChatStore.getState().store.chats;
    const remaining = [...receivedIds].filter((id) => chats[id]).length;
    for (let page = Math.floor(remaining / SESSION_PAGE_SIZE) + 1; ; page += 1) {
      const result = await requestSessions(`page=${page}&page_size=${SESSION_PAGE_SIZE}`);
      if (!result || version !== listVersion || useAuthStore.getState().authUser?.user_id !== userId) return;
      const fresh = result.rows.filter((row) => !receivedIds.has(row.chat_id));
      fresh.forEach((row) => receivedIds.add(row.chat_id));
      addSessions(fresh);
      next = { received: receivedIds.size, hasMore: result.hasMore };
      if (fresh.length || !result.hasMore) return;
    }
  } catch { /* keep what is listed */ } finally {
    if (version === listVersion) useSessionPages.setState({ ...next, loading: false });
  }
}

function addSessions(rows: SessionRow[]): void {
  if (!rows.length) return;
  const state = useChatStore.getState();
  state.updateStore((prev) => {
    const chats: Record<string, ChatItem> = { ...prev.chats };
    const listed = new Set(prev.order);
    const order = [...prev.order];
    for (const row of rows) {
      const prior = chats[row.chat_id];
      // Messages already read from the database stay; a browser copy is dropped and read again when opened.
      const loaded = state.loadedMsgIds.has(row.chat_id) || state.currentChatId === row.chat_id;
      chats[row.chat_id] = { ...sessionToChatItem(row, prior), messages: loaded ? prior?.messages ?? [] : [] };
      if (!listed.has(row.chat_id)) order.push(row.chat_id);
    }
    return { ...prev, chats, order };
  });
  rows.forEach((row) => state.addBackendSessionId(row.chat_id));
}
