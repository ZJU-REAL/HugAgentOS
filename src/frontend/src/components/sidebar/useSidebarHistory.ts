import { useCallback, useMemo } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { isLocalChat, isLocalProject } from '../../api/core';
import { t } from '../../i18n';
import { useChatStore, useSidebarOrderStore } from '../../stores';
import { useProjectStore } from '../../stores/projectStore';
import type { ChatItem, ChatStore } from '../../types';
import { isAutomationHistoryChat } from '../../utils/history';
import { compareSidebarItems } from '../../utils/sidebarOrder';
import { useEffectiveSidebarLocationFilter } from '../../stores/sidebarLocationFilterStore';
import { matchesLocation } from './locationFilter';
export interface SidebarProjectGroup {
  projectId: string;
  name: string;
  pinned: boolean;
  canAdmin: boolean;
  /** Project creator or team owner: the only roles allowed to remove the project. */
  canDelete: boolean;
  /** false = not in the project list, rebuilt from a leftover chat.projectId. */
  known: boolean;
  isLocal: boolean;
  isTeam: boolean;
  items: ChatItem[];
  lastActivity: number;
}

// What a sidebar row shows or sorts by. Messages are not part of it: streaming must not reach the list.
const ROW_FIELDS = ['title', 'pinned', 'favorite', 'updatedAt', 'projectId', 'projectName', 'automationRun',
  'automationTaskId', 'agentName', 'personalAgentTask', 'planChat'] as const satisfies readonly (keyof ChatItem)[];
const sameRow = (a: ChatItem, b: ChatItem) => ROW_FIELDS.every(key => a[key] === b[key]);

// One row object per chat, kept while its row fields are equal, so the selected list stays shallow-equal
// across streaming flushes. Rows read `messages` only from the store, never from these objects.
let rows = new Map<string, ChatItem>();
let listed: { store: ChatStore | null; list: ChatItem[] } = { store: null, list: [] };
function sidebarChats(store: ChatStore): ChatItem[] {
  if (listed.store === store) return listed.list;
  const next = new Map<string, ChatItem>();
  const list: ChatItem[] = [];
  for (const id of store.order) {
    const chat = store.chats[id];
    if (!chat || isAutomationHistoryChat(chat)) continue;
    const previous = rows.get(id);
    const row = previous && sameRow(previous, chat) ? previous : chat;
    next.set(id, row);
    list.push(row);
  }
  rows = next;
  listed = { store, list };
  return list;
}

// Lists handed to memoized rows keep their identity while their rows are the same, so a change
// elsewhere in the sidebar does not re-render every row of an unchanged group.
const lists = new Map<string, ChatItem[]>();
/** Collapse-state key of a project group in the sidebar. */
export const projectKey = (id: string) => 'project:' + id;

export function stableList(key: string, next: ChatItem[]): ChatItem[] {
  const previous = lists.get(key);
  if (previous && previous.length === next.length && previous.every((item, i) => item === next[i])) return previous;
  lists.set(key, next);
  return next;
}
// One getter per list key, so memoized rows can read their current group when dropped
// without re-rendering every time the group changes.
const getters = new Map<string, () => ChatItem[]>();
export function listGetter(key: string): () => ChatItem[] {
  let getter = getters.get(key);
  if (!getter) { getter = () => lists.get(key) ?? []; getters.set(key, getter); }
  return getter;
}
const groupCache = new Map<string, SidebarProjectGroup>();
function stableGroup(next: SidebarProjectGroup): SidebarProjectGroup {
  const items = stableList(projectKey(next.projectId), next.items);
  const previous = groupCache.get(next.projectId);
  if (previous && previous.items === items && (Object.keys(next) as (keyof SidebarProjectGroup)[])
    .every(key => key === 'items' || previous[key] === next[key])) return previous;
  const group = { ...next, items };
  groupCache.set(next.projectId, group);
  return group;
}

export function useSidebarHistory() {
  const chats = useChatStore(useShallow(s => sidebarChats(s.store)));
  const projects = useProjectStore(s => s.list);
  const manualOrder = useSidebarOrderStore(s => s.order);
  // Local + cloud mode can narrow the list to one location (title-bar filter); elsewhere this is always 'all'.
  const locationFilter = useEffectiveSidebarLocationFilter();
  const sortedHistoryList = useMemo(() => {
    const index = new Map(manualOrder.map((id, i) => [id, i]));
    // A chat in a local project counts as local (isLocalChat follows its project), so project groups stay whole.
    return chats.filter(item => matchesLocation(locationFilter, isLocalChat(item.id))).sort((a, b) => compareSidebarItems(a, b, index));
  }, [chats, manualOrder, locationFilter]);
  const knownProjectIds = useMemo(
    () => new Set(projects.map((p) => p.project_id)),
    [projects],
  );

  /** A chat whose project is neither listed nor has a cached name (typically deleted). Orphans stay in History,
   *  avoiding a nameless project group. */
  const isProjectOrphan = useCallback(
    (item: ChatItem) =>
      !!item.projectId && !knownProjectIds.has(item.projectId) && !item.projectName,
    [knownProjectIds],
  );

  const historyItems = useMemo(
    () => stableList('history', sortedHistoryList.filter(item => !item.automationRun && (!item.projectId || isProjectOrphan(item)))),
    [sortedHistoryList, isProjectOrphan]);

  // One group per listed project. A project missing from the list (not fetched / lost access) gets a fallback group
  // under the name its chats cached, so these chats don't vanish from the sidebar.
  const projectGroups = useMemo<SidebarProjectGroup[]>(() => {
    const chatsByProject = new Map<string, ChatItem[]>();
    for (const item of sortedHistoryList) {
      if (item.automationRun || !item.projectId || isProjectOrphan(item)) continue;
      const arr = chatsByProject.get(item.projectId);
      if (arr) arr.push(item); else chatsByProject.set(item.projectId, [item]);
    }
    const groups: SidebarProjectGroup[] = projects.map((p) => {
      const items = chatsByProject.get(p.project_id) || [];
      return {
        projectId: p.project_id,
        name: p.name,
        pinned: !!p.pinned,
        canAdmin: p.permission === 'admin',
        canDelete: !!p.is_owner,
        known: true,
        isLocal: (p.kind as string) === "local",
        isTeam: false,
        items,
        lastActivity: Math.max(
          p.last_activity_at ? new Date(p.last_activity_at).getTime() : 0,
          ...items.map((i) => i.updatedAt || 0),
        ),
      };
    });
    for (const [pid, items] of chatsByProject) {
      if (knownProjectIds.has(pid)) continue;
      groups.push({
        projectId: pid,
        name: items.find((i) => i.projectName)?.projectName || t('项目'),
        pinned: false,
        canAdmin: false,
        canDelete: false,
        known: false,
        isLocal: isLocalProject(pid),
        isTeam: false,
        items,
        lastActivity: Math.max(...items.map((i) => i.updatedAt || 0)),
      });
    }
    return groups.filter(group => matchesLocation(locationFilter, group.isLocal))
      .sort((a, b) => (Number(b.pinned) - Number(a.pinned)) || (b.lastActivity - a.lastActivity))
      .map(stableGroup);
  }, [sortedHistoryList, projects, knownProjectIds, isProjectOrphan, locationFilter]);

  /** Every conversation regardless of project, for the list grouped by day. */
  const allItems = useMemo(() => stableList('all', sortedHistoryList.filter(item => !item.automationRun)), [sortedHistoryList]);
  return { projectGroups, historyItems, allItems };
}
