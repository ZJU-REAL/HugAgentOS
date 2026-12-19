import type { ReactNode } from 'react';
import { create } from 'zustand';
import type { DesignPickInfo, FileConfirmInfo, UpdateCategory, UpdateEntry, UserQuestionRequest } from '../types';
import type { SearchResultItem } from '../api';
import { loadThemeMode, saveThemeMode, type ThemeMode } from '../theme';

export type HistoryTimeFilter = 'all' | 'today' | '7d' | '30d';
export type UpdateFilter = '全部' | UpdateCategory;

const resolvedUserQuestionKeys = new Set<string>();
const MAX_RESOLVED_USER_QUESTION_KEYS = 2048;
const userQuestionKey = (chatId: string, requestId: string) => `${chatId}\u0000${requestId}`;
const wasUserQuestionResolved = (chatId: string, requestId: string) => resolvedUserQuestionKeys.has(userQuestionKey(chatId, requestId));
function markUserQuestionResolved(chatId: string, requestId: string): void {
  resolvedUserQuestionKeys.add(userQuestionKey(chatId, requestId));
  if (resolvedUserQuestionKeys.size <= MAX_RESOLVED_USER_QUESTION_KEYS) return;
  const oldest = resolvedUserQuestionKeys.values().next().value;
  if (typeof oldest === 'string') resolvedUserQuestionKeys.delete(oldest);
}

const SEARCH_DEFAULTS = { searchModalOpen: false, searchKeyword: '', searchResults: [] as SearchResultItem[], searchLoading: false, historyTimeFilter: 'all' as HistoryTimeFilter, historyTopicFilter: 'all' };

function enqueueInMap<T>(map: Record<string, T[]>, chatId: string, item: T, idOf: (x: T) => string): Record<string, T[]> | null {
  const q = map[chatId] ?? [], id = idOf(item);
  if (q.some((x) => idOf(x) === id)) return null;
  return { ...map, [chatId]: [...q, item] };
}

function removeFromMap<T>(map: Record<string, T[]>, chatId: string, id: string, idOf: (x: T) => string): Record<string, T[]> | null {
  const q = map[chatId];
  if (!q?.some((x) => idOf(x) === id)) return null;
  const rest = q.filter((x) => idOf(x) !== id);
  const next = { ...map };
  if (rest.length) next[chatId] = rest; else delete next[chatId];
  return next;
}

function replaceQueueInMap<T>(map: Record<string, T[]>, chatId: string, clean: T[], idOf: (x: T) => string): Record<string, T[]> | null {
  const cur = map[chatId];
  if (cur && cur.length === clean.length && cur.every((x, i) => idOf(x) === idOf(clean[i]))) return null;
  const next = { ...map };
  if (clean.length) next[chatId] = clean; else delete next[chatId];
  return next;
}

interface UIState {
  siderCollapsed: boolean;
  searchModalOpen: boolean;
  searchKeyword: string;
  searchResults: SearchResultItem[];
  searchLoading: boolean;
  historyTimeFilter: HistoryTimeFilter;
  historyTopicFilter: string;
  editingChatId: string | null;
  editingTitle: string;
  previewImage: { url: string; name: string } | null;
  detailModal: { title: string; body: ReactNode } | null;
  activeUpdateFilter: UpdateFilter;
  featureUpdates: UpdateEntry[];
  themeMode: ThemeMode;
  pendingConfirm: Record<string, FileConfirmInfo[]>;
  pendingDesignPick: Record<string, DesignPickInfo | undefined>;
  pendingUserQuestions: Record<string, UserQuestionRequest[]>;
  setSiderCollapsed: (v: boolean) => void;
  toggleSider: () => void;
  openSearchModal: () => void;
  closeSearchModal: () => void;
  setSearchKeyword: (keyword: string) => void;
  setSearchResults: (results: SearchResultItem[]) => void;
  setSearchLoading: (v: boolean) => void;
  setHistoryTimeFilter: (filter: HistoryTimeFilter) => void;
  setHistoryTopicFilter: (topic: string) => void;
  setEditingChatId: (id: string | null) => void;
  setEditingTitle: (title: string) => void;
  setPreviewImage: (image: { url: string; name: string } | null) => void;
  setDetailModal: (modal: { title: string; body: ReactNode } | null) => void;
  setActiveUpdateFilter: (filter: UpdateFilter) => void;
  setFeatureUpdates: (updates: UpdateEntry[]) => void;
  setThemeMode: (mode: ThemeMode) => void;
  enqueuePendingConfirm: (chatId: string, info: FileConfirmInfo) => void;
  resolvePendingConfirm: (chatId: string, confirmId: string) => void;
  clearPendingConfirm: (chatId: string) => void;
  hydratePendingConfirmQueue: (chatId: string, infos: FileConfirmInfo[]) => void;
  hydratePendingConfirms: (list: Array<{ chatId: string; info: FileConfirmInfo }>) => void;
  setPendingDesignPick: (chatId: string, info: DesignPickInfo | null) => void;
  enqueuePendingUserQuestion: (chatId: string, request: UserQuestionRequest) => void;
  resolvePendingUserQuestion: (chatId: string, requestId: string) => void;
  hydratePendingUserQuestionQueue: (chatId: string, requests: UserQuestionRequest[]) => void;
  hydratePendingUserQuestions: (list: Array<{ chatId: string; request: UserQuestionRequest }>) => void;
}

const confirmIdOf = (x: FileConfirmInfo) => x.confirmId;
const questionIdOf = (x: UserQuestionRequest) => x.requestId;
const validQuestion = (chatId: string, req?: UserQuestionRequest) =>
  !!(chatId && req?.requestId && req.questions.length && !wasUserQuestionResolved(chatId, req.requestId));

export const useUIStore = create<UIState>((set) => ({
  siderCollapsed: false,
  ...SEARCH_DEFAULTS,
  editingChatId: null, editingTitle: '', previewImage: null, detailModal: null,
  activeUpdateFilter: '全部', featureUpdates: [], themeMode: loadThemeMode(),
  pendingConfirm: {}, pendingDesignPick: {}, pendingUserQuestions: {},

  setSiderCollapsed: (siderCollapsed) => set({ siderCollapsed }),
  toggleSider: () => set((s) => ({ siderCollapsed: !s.siderCollapsed })),
  openSearchModal: () => set({ searchModalOpen: true }),
  closeSearchModal: () => set(SEARCH_DEFAULTS),
  setSearchKeyword: (searchKeyword) => set({ searchKeyword }),
  setSearchResults: (searchResults) => set({ searchResults }),
  setSearchLoading: (searchLoading) => set({ searchLoading }),
  setHistoryTimeFilter: (historyTimeFilter) => set({ historyTimeFilter }),
  setHistoryTopicFilter: (historyTopicFilter) => set({ historyTopicFilter }),
  setEditingChatId: (editingChatId) => set({ editingChatId }),
  setEditingTitle: (editingTitle) => set({ editingTitle }),
  setPreviewImage: (previewImage) => set({ previewImage }),
  setDetailModal: (detailModal) => set({ detailModal }),
  setActiveUpdateFilter: (activeUpdateFilter) => set({ activeUpdateFilter }),
  setFeatureUpdates: (featureUpdates) => set({ featureUpdates }),
  setThemeMode: (themeMode) => { saveThemeMode(themeMode); set({ themeMode }); },

  enqueuePendingConfirm: (chatId, info) => set((s) => {
    if (!chatId || !info?.confirmId) return s;
    const next = enqueueInMap(s.pendingConfirm, chatId, info, confirmIdOf);
    return next ? { pendingConfirm: next } : s;
  }),
  resolvePendingConfirm: (chatId, confirmId) => set((s) => {
    const next = removeFromMap(s.pendingConfirm, chatId, confirmId, confirmIdOf);
    return next ? { pendingConfirm: next } : s;
  }),
  clearPendingConfirm: (chatId) => set((s) => {
    if (!s.pendingConfirm[chatId]) return s;
    const next = { ...s.pendingConfirm }; delete next[chatId];
    return { pendingConfirm: next };
  }),
  hydratePendingConfirmQueue: (chatId, infos) => set((s) => {
    const next = replaceQueueInMap(s.pendingConfirm, chatId, (infos || []).filter((x) => x?.confirmId), confirmIdOf);
    return next ? { pendingConfirm: next } : s;
  }),
  hydratePendingConfirms: (list) => set((s) => {
    const next = { ...s.pendingConfirm }; let changed = false;
    for (const { chatId, info } of list) if (chatId && info?.confirmId && !(next[chatId]?.length)) { next[chatId] = [info]; changed = true; }
    return changed ? { pendingConfirm: next } : s;
  }),
  setPendingDesignPick: (chatId, info) => set((s) => {
    if (!chatId) return s;
    const valid = !!info?.confirmId;
    if (!valid && !s.pendingDesignPick[chatId]) return s;
    const next = { ...s.pendingDesignPick };
    if (valid) next[chatId] = info as DesignPickInfo; else delete next[chatId];
    return { pendingDesignPick: next };
  }),
  enqueuePendingUserQuestion: (chatId, request) => set((s) => {
    if (!validQuestion(chatId, request)) return s;
    const next = enqueueInMap(s.pendingUserQuestions, chatId, request, questionIdOf);
    return next ? { pendingUserQuestions: next } : s;
  }),
  resolvePendingUserQuestion: (chatId, requestId) => set((s) => {
    if (!chatId || !requestId) return s;
    markUserQuestionResolved(chatId, requestId);
    const next = removeFromMap(s.pendingUserQuestions, chatId, requestId, questionIdOf);
    return next ? { pendingUserQuestions: next } : s;
  }),
  hydratePendingUserQuestionQueue: (chatId, requests) => set((s) => {
    const next = replaceQueueInMap(s.pendingUserQuestions, chatId, (requests || []).filter((r) => validQuestion(chatId, r)), questionIdOf);
    return next ? { pendingUserQuestions: next } : s;
  }),
  hydratePendingUserQuestions: (list) => set((s) => {
    const next = { ...s.pendingUserQuestions }; let changed = false;
    for (const { chatId, request } of list) {
      if (!validQuestion(chatId, request)) continue;
      const q = next[chatId] ?? [];
      if (q.some((x) => x.requestId === request.requestId)) continue;
      next[chatId] = [...q, request]; changed = true;
    }
    return changed ? { pendingUserQuestions: next } : s;
  }),
}));
