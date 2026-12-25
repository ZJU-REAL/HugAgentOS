import { create } from 'zustand';
import { getFavoriteChats, updateSession } from '../api';
import { t } from '../i18n';
import { navigateTo,pathForPanel,subsFromPath } from '../routing/navigation';
import { mySpaceTabFromSubs } from '../routing/subPages';
import type {
  AutomationTask,
  MySpaceTab,
  ResourceItem,
} from '../types';
import { AUTOMATION_FAVORITE_CHAT_PREFIX, AUTOMATION_FAVORITE_ITEM_PREFIX, LIST_PAGE_SIZE } from '../constants/workspace';
import { useAutomationChatStore } from './automationChatStore';
import { useAutomationStore } from './automationStore';

function isAutomationFavoriteChatId(chatId: string): boolean {
  return chatId.startsWith(AUTOMATION_FAVORITE_CHAT_PREFIX);
}

function isAutomationFavoriteItem(item: ResourceItem): boolean {
  return typeof item.source_chat_id === 'string' && isAutomationFavoriteChatId(item.source_chat_id);
}

function toTime(value?: string): number {
  if (!value) return 0;
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? 0 : parsed;
}

function getAutomationTaskTitle(task: AutomationTask): string {
  const promptTitle = task.prompt?.trim();
  return task.name?.trim()
    || (promptTitle ? promptTitle.slice(0, 48) : '')
    || t('定时任务');
}

function getAutomationTaskPreview(task: AutomationTask): string {
  const description = task.description?.trim();
  const prompt = task.prompt?.trim();
  if (description) return description;
  if (prompt) return prompt;
  return t('已执行 {n} 次', { n: task.run_count });
}

function matchesAutomationFavoriteKeyword(item: ResourceItem, keyword?: string): boolean {
  if (!keyword) return true;
  const q = keyword.trim().toLowerCase();
  if (!q) return true;
  return [item.name, item.source_chat_title, item.content_preview]
    .filter((value): value is string => typeof value === 'string' && value.trim().length > 0)
    .some((value) => value.toLowerCase().includes(q));
}

function dedupeAndSortFavorites(items: ResourceItem[]): ResourceItem[] {
  const deduped = new Map<string, ResourceItem>();
  items.forEach((item) => deduped.set(item.id, item));
  return Array.from(deduped.values()).sort(
    (a, b) => toTime(b.created_at) - toTime(a.created_at),
  );
}

async function loadAutomationFavoriteItems(keyword?: string): Promise<ResourceItem[]> {
  const automationStore = useAutomationChatStore.getState();
  const favoriteTaskIds = Object.entries(automationStore.sidebarPrefs)
    .filter(([, pref]) => pref.favorite)
    .map(([taskId]) => taskId);

  if (favoriteTaskIds.length === 0) {
    return [];
  }

  let tasksById = new Map(
    useAutomationStore.getState().tasks.map((task) => [task.task_id, task] as const),
  );

  if (favoriteTaskIds.some((taskId) => !tasksById.has(taskId))) {
    try {
      await useAutomationStore.getState().fetchTasks();
      const remoteTasks = useAutomationStore.getState().tasks;
      tasksById = new Map(remoteTasks.map((task) => [task.task_id, task] as const));
    } catch (error) {
      console.error('Failed to load automation sidebar tasks for favorites:', error);
    }
  }

  return favoriteTaskIds
    .map((taskId) => tasksById.get(taskId))
    .filter((task): task is AutomationTask => !!task)
    .map((task) => {
      const title = getAutomationTaskTitle(task);
      return {
        id: `${AUTOMATION_FAVORITE_ITEM_PREFIX}${task.task_id}`,
        type: 'favorite' as const,
        name: title,
        source_chat_id: `${AUTOMATION_FAVORITE_CHAT_PREFIX}${task.task_id}`,
        source_chat_title: title,
        content_preview: getAutomationTaskPreview(task),
        created_at: task.last_run_at || task.updated_at || task.created_at,
      };
    })
    .filter((item) => matchesAutomationFavoriteKeyword(item, keyword));
}

interface MySpaceState {
  favorites: ResourceItem[];
  loading: boolean;
  tab: MySpaceTab;
  /** 会话收藏列表的筛选词 */
  searchKeyword: string;
  /** 搜索弹窗是否打开——形态对齐左侧边栏的全局搜索，不占用 Tab */
  searchOpen: boolean;
  /** 搜索弹窗的关键词：跨云文档 / 知识库 / 会话收藏 / 分享记录，与 searchKeyword 互不影响 */
  globalQuery: string;
  favPage: number;
  favTotal: number;
  favHasMore: boolean;
  /** File-assets inner sub-Tab: personal files / team folders */
  assetScope: 'personal' | 'team';
  /** `sub` 是该模块内的下级页（知识库的公共 / 私有），要随这一次跳转一起给出。 */
  setTab: (tab: MySpaceTab, sub?: string) => void;
  /** 地址已经是目标模块时（直接打开链接、前进后退）只把数据切过去，不再跳一次——
   *  再跳会丢掉地址里更下一级的段（`/my-space/kb/private` → `/my-space/kb`）。 */
  syncTab: (tab: MySpaceTab) => void;
  setSearchKeyword: (keyword: string) => void;
  setGlobalQuery: (query: string) => void;
  openSearch: () => void;
  closeSearch: () => void;
  fetchFavorites: (reset?: boolean) => Promise<void>;
  unfavoriteChat: (chatId: string) => Promise<void>;
  removeFavorite: (chatId: string) => void;
  loadMore: () => Promise<void>;
  setAssetScope: (scope: 'personal' | 'team') => void;
  /** A folder another view asked My Space to open; the file browser consumes it. */
  pendingFolder: { space: string; path: string } | null;
  /** Jump to the files tab with this space and folder open. */
  openSpaceFolder: (space: string, path: string) => void;
  clearPendingFolder: () => void;
}

export const useMySpaceStore = create<MySpaceState>((set, get) => ({
  favorites: [],
  loading: false,
  // 初值取自地址（`/my-space/<模块>`）；浏览器里不再存第二份
  tab: mySpaceTabFromSubs(subsFromPath()),
  searchKeyword: '',
  favPage: 1,
  favTotal: 0,
  favHasMore: false,
  assetScope: 'personal',
  pendingFolder: null,
  globalQuery: '',
  setGlobalQuery: (query) => set({ globalQuery: query }),
  searchOpen: false,
  openSearch: () => set({ searchOpen: true }),
  // 关掉就把关键词一并清掉，下次打开是干净的
  closeSearch: () => set({ searchOpen: false, globalQuery: '' }),
  setTab: (tab, sub) => {
    navigateTo(pathForPanel('my_space', tab, sub));
    get().syncTab(tab);
  },
  syncTab: (tab) => {
    set({ tab, favPage: 1, favorites: [], favHasMore: false });
    if (tab === 'favorites') void get().fetchFavorites(true);
  },

  setSearchKeyword: (keyword) => set({ searchKeyword: keyword }),

  openSpaceFolder: (space, path) => {
    set({ pendingFolder: { space, path } });
    get().setAssetScope(space === 'personal' ? 'personal' : 'team');
    get().setTab('assets');
  },
  clearPendingFolder: () => set({ pendingFolder: null }),

  setAssetScope: (scope) => set({ assetScope: scope }),

  fetchFavorites: async (reset = false) => {
    const { searchKeyword, favPage, favorites } = get();
    const currentPage = reset ? 1 : favPage;
    set({ loading: true });
    try {
      const [res, automationItems] = await Promise.all([
        getFavoriteChats({
          keyword: searchKeyword || undefined,
          page: currentPage,
          page_size: LIST_PAGE_SIZE,
        }),
        loadAutomationFavoriteItems(searchKeyword || undefined),
      ]);
      const items = res.items || [];
      const existingBackendItems = reset
        ? []
        : favorites.filter((item) => !isAutomationFavoriteItem(item));
      set({
        favorites: dedupeAndSortFavorites([...automationItems, ...existingBackendItems, ...items]),
        favTotal: res.total + automationItems.length,
        favPage: currentPage,
        favHasMore: res.has_more,
        loading: false,
      });
    } catch (e) {
      console.error('Failed to fetch favorites:', e);
      set({ loading: false });
    }
  },

  unfavoriteChat: async (chatId) => {
    try {
      if (isAutomationFavoriteChatId(chatId)) {
        const taskId = chatId.slice(AUTOMATION_FAVORITE_CHAT_PREFIX.length);
        useAutomationChatStore.getState().setSidebarFavorite(taskId, false);
        return;
      }
      await updateSession(chatId, { favorite: false });
    } catch (e) {
      console.error('Failed to unfavorite chat:', e);
      throw e;
    }
  },

  removeFavorite: (chatId) => {
    set((state) => {
      const exists = state.favorites.some((item) => item.source_chat_id === chatId);
      return {
        favorites: state.favorites.filter((item) => item.source_chat_id !== chatId),
        favTotal: exists ? Math.max(0, state.favTotal - 1) : state.favTotal,
      };
    });
  },

  loadMore: async () => {
    const { tab, favPage, favHasMore, loading, fetchFavorites } = get();
    if (loading || tab !== 'favorites' || !favHasMore) return; // prevent concurrent fetches from rapid scroll
    set({ favPage: favPage + 1 });
    await fetchFavorites();
  },
}));
