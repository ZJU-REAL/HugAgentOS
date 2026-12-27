import { Check, ChevronRight, Ellipsis, FolderOpen, FolderPlus, Plus, SquarePen } from 'lucide-react';
import { Dropdown, type MenuProps } from 'antd';
import { AnimatePresence } from 'motion/react';
import { memo, useCallback, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { loadMoreSessions, useSessionPages } from '../../hooks/sessionPages';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import { t } from '../../i18n';
import { useLocation } from 'react-router';
import { PersonalAgentSidebarEntry } from '../../personalAgentEdition';
import { chatIdFromPath, panelFromPath } from '../../routing/navigation';
import { loadJsonPref, saveJsonPref } from '../../storage';
import { useChatStore, useSidebarOrderStore } from '../../stores';
import { projectCreationTargets, useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { useEffectiveSidebarLocationFilter } from '../../stores/sidebarLocationFilterStore';
import { projectKindIcon } from '../projects/projectKindIcon';
import type { ChatItem } from '../../types';
import { daysAgo } from '../../utils/listTime';
import { LAYOUT_ANIM_MAX_ITEMS } from '../../utils/motionTokens';
import { pickLocalFolder } from '../desktop/hybrid/localPlane';
import { ContinuousLoadSentinel } from '../common';
import CreateProjectModal from '../projects/CreateProjectModal';
import { ChatSidebarItem } from './ChatSidebarItem';
import { ProjectSidebarGroup } from './ProjectSidebarGroup';
import type { SidebarProps } from './sidebarTypes';
import { needsAttention, useChatStatus } from './useChatStatus';
import { listGetter, projectKey, stableList, useSidebarHistory } from './useSidebarHistory';

const SHOW_PROJECTS_PREF_KEY = 'hugagent_ui_sidebar_show_projects_v1';
const PROJECT_SORT_PREF_KEY = 'hugagent_ui_sidebar_project_sort_v1';
type ProjectSort = 'activity' | 'name';

export function HistorySkeleton({ rows = 8 }: { rows?: number }) {
  return <div className="jx-historySkeletonList" role="status" aria-busy="true" aria-label={t('加载中')}>
    {Array.from({ length: rows }, (_, i) => <div key={i}><div className="jx-skeletonBlock" /></div>)}
  </div>;
}

/** The shell passes new handler closures on every render; rows are memoized, so they get one object
 *  for the sidebar's lifetime that forwards to the latest handlers. */
function useStableActions(actions: SidebarProps): SidebarProps {
  const latest = useRef(actions);
  useLayoutEffect(() => { latest.current = actions; });
  return useMemo(() => ({
    onNewChat: () => latest.current.onNewChat(),
    onNewProjectChat: (projectId, projectName) => latest.current.onNewProjectChat(projectId, projectName),
    onDeleteChat: id => latest.current.onDeleteChat(id),
    onTogglePinned: id => latest.current.onTogglePinned(id),
    onToggleFavorite: id => latest.current.onToggleFavorite(id),
    onStartRename: item => latest.current.onStartRename(item),
    onCommitRename: id => latest.current.onCommitRename(id),
    onExportChat: id => latest.current.onExportChat(id),
    onSelectChat: id => latest.current.onSelectChat(id),
    onSetPanel: (panel, sub) => latest.current.onSetPanel(panel, sub),
  }), []);
}

export function ChatSidebar({ actions, children, navigation }: { actions: SidebarProps; children?: ReactNode; navigation?: ReactNode }) {
  // The shell re-renders with new handlers often; the memoized body only re-renders for its own state.
  return <ChatSidebarBody actions={useStableActions(actions)} navigation={navigation}>{children}</ChatSidebarBody>;
}

const ChatSidebarBody = memo(function ChatSidebarBody({ actions, children, navigation }: { actions: SidebarProps; children?: ReactNode; navigation?: ReactNode }) {
  const { projectGroups, historyItems, allItems } = useSidebarHistory();
  const loading = useChatStore(s => s.chatsLoading);
  const pages = useSessionPages();
  const chatStatus = useChatStatus();
  const mobile = useIsMobileViewport();
  // Rows learn whether they are open from here, so a navigation re-renders only the rows it changes.
  const { pathname } = useLocation();
  const panel = panelFromPath(pathname);
  const activeChatId = panel === 'chat' || panel === 'automation' ? chatIdFromPath(pathname) : null;
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const dragScopeRef = useRef<string | null>(null);
  const [showProjects, setShowProjects] = useState(() => loadJsonPref(SHOW_PROJECTS_PREF_KEY, { show: true }).show !== false);
  const [projectSort, setProjectSort] = useState<ProjectSort>(() => loadJsonPref(PROJECT_SORT_PREF_KEY, { sort: 'activity' }).sort === 'name' ? 'name' : 'activity');
  const [createProjectOpen, setCreateProjectOpen] = useState(false);
  const manualOrder = useSidebarOrderStore(s => s.order.length > 0);
  const isDesktop = useDeploymentModeStore(s => s.isDesktop);
  const provisionMode = useDeploymentModeStore(s => s.provisionMode);
  const { cloud: canCreateCloudProject, local: canCreateLocalProject } = projectCreationTargets(isDesktop, provisionMode);
  const locationFilter = useEffectiveSidebarLocationFilter();
  const sortedProjectGroups = useMemo(() => projectSort === 'name'
    ? [...projectGroups].sort((a, b) => (Number(b.pinned) - Number(a.pinned)) || a.name.localeCompare(b.name))
    : projectGroups, [projectGroups, projectSort]);

  const attention = (item: ChatItem) => needsAttention(chatStatus(item.id));
  // Without project groups (the phone drawer, or turned off here) conversations are grouped by day,
  // with the ones waiting for the user first.
  const byDay = mobile || !showProjects;
  const groups = useMemo(() => byDay ? dayGroups(allItems, item => chatStatus(item.id).status === 'waiting')
    : [{ key: 'history', label: t('历史对话'), items: historyItems }], [byDay, allItems, historyItems, chatStatus]);
  const collapse = useCallback((keys: string[], value: boolean) =>
    setCollapsed(previous => ({ ...previous, ...Object.fromEntries(keys.map(key => [key, value])) })), []);

  // Row lists keep their identity while their rows are the same (see stableList), so memoized rows skip re-rendering.
  const renderItems = (items: ChatItem[], scopeKey: string, listKey: string) => <RowList items={items} scopeKey={scopeKey} listKey={listKey}
    dragScopeRef={dragScopeRef} actions={actions} activeChatId={items.some(item => item.id === activeChatId) ? activeChatId : null} />;

  const option = (key: string, label: string, on: boolean, onClick: () => void) => ({ key, label, extra: on ? <Check /> : undefined, onClick });
  const showProjectsOption = option('show-projects', t('显示项目'), showProjects, () => {
    setShowProjects(!showProjects);
    saveJsonPref(SHOW_PROJECTS_PREF_KEY, { show: !showProjects });
  });
  const organize = (keys: string[]): NonNullable<MenuProps['items']> => [
    { type: 'divider' },
    { key: 'expand-all', label: t('全部展开'), onClick: () => collapse(keys, false) },
    { key: 'collapse-all', label: t('全部收起'), onClick: () => collapse(keys, true) },
  ];
  const sortProjects = (sort: ProjectSort) => { setProjectSort(sort); saveJsonPref(PROJECT_SORT_PREF_KEY, { sort }); };
  const historyMenu: MenuProps['items'] = [
    option('sort-recent', t('最近更新在前'), !manualOrder, () => { if (manualOrder) useSidebarOrderStore.getState().resetOrder(); }),
    { ...option('sort-manual', t('手动排序'), manualOrder, () => {}), disabled: !manualOrder, title: manualOrder ? '' : t('拖拽对话即可调整顺序') },
    ...organize(groups.map(group => group.key)),
    { type: 'divider' }, showProjectsOption,
  ];
  const projectMenu: MenuProps['items'] = [
    option('sort-activity', t('最近活跃在前'), projectSort === 'activity', () => sortProjects('activity')),
    option('sort-name', t('按名称'), projectSort === 'name', () => sortProjects('name')),
    ...organize(projectGroups.map(pg => projectKey(pg.projectId))),
    { key: 'all-projects', label: t('全部项目'), onClick: () => actions.onSetPanel('projects') },
    { type: 'divider' }, showProjectsOption,
  ];
  // 新建入口跟随运行形态（同项目面板）：双模式给云端/本地二选一，单一形态直接进对应流程。
  const newProjectButton = (onClick?: () => void) =>
    <button type="button" className="jx-rowAction" aria-label={t('新建项目')} title={t('新建项目')} onClick={onClick}><Plus /></button>;
  const newProject = isDesktop && canCreateCloudProject && canCreateLocalProject
    ? <Dropdown trigger={['click']} placement="bottomRight" classNames={{ root: 'jx-rowMenu' }} menu={{ items: [
        { key: 'cloud', icon: projectKindIcon('personal', FolderPlus), label: t('新建云端项目'), onClick: () => setCreateProjectOpen(true) },
        { key: 'local', icon: <FolderOpen />, label: t('打开本机文件夹'), onClick: pickLocalFolder },
      ] }}>{newProjectButton()}</Dropdown>
    : (canCreateCloudProject || canCreateLocalProject) && newProjectButton(canCreateCloudProject ? () => setCreateProjectOpen(true) : pickLocalFolder);

  const projectsCollapsed = !!collapsed.projects;
  const waitingInProjects = projectsCollapsed ? stableList('folded:projects', projectGroups.flatMap(pg => pg.items).filter(attention)) : [];
  return <>
    <button type="button" className="jx-newChatBtn" onClick={actions.onNewChat}><Plus aria-hidden="true" /><span>{t('新建对话')}</span></button>
    {navigation}
    {/* 个人助理在云端运行，只看本机对话时不列出（desk-67）。 */}
    {locationFilter !== 'local' && <PersonalAgentSidebarEntry onOpen={() => actions.onSetPanel('personal_agent')} />}
    <div className="jx-sidebarScrollArea">
      {children}
      {loading && <HistorySkeleton />}
      {!loading && !byDay && <HistoryGroup label={t('项目')} collapsed={projectsCollapsed} onCollapse={value => collapse(['projects'], value)} actions={<>
        <GroupMenu label={t('项目列表更多操作')} items={projectMenu} />{newProject}
      </>}>
        {projectsCollapsed ? renderItems(waitingInProjects, 'projects', 'folded:projects')
          : sortedProjectGroups.map(pg => <ProjectSidebarGroup key={pg.projectId} pg={pg} actions={actions} dragScopeRef={dragScopeRef}
              chatPanel={panel === 'chat'} activeChatId={pg.items.some(item => item.id === activeChatId) ? activeChatId : null}
              collapsed={!!collapsed[projectKey(pg.projectId)]} collapse={collapse} />)}
      </HistoryGroup>}
      {!loading && groups.map((group, index) => <HistoryGroup key={group.key} label={group.label}
        collapsed={!!collapsed[group.key]} onCollapse={value => collapse([group.key], value)}
        actions={index === 0 && !mobile && <>
          <GroupMenu label={t('历史对话更多操作')} items={historyMenu} />
          <button type="button" className="jx-rowAction" aria-label={t('新建对话')} title={t('新建对话')} onClick={actions.onNewChat}><SquarePen /></button>
        </>}>
        {collapsed[group.key]
          ? renderItems(stableList('folded:' + group.key, group.items.filter(attention)), group.key, 'folded:' + group.key)
          : renderItems(group.items, group.key, byDay ? 'day:' + group.key : 'history')}
      </HistoryGroup>)}
      {/* A folded last group or a this-computer-only list would keep the end in view and read every page. */}
      {!loading && locationFilter !== 'local' && !collapsed[groups[groups.length - 1].key] && <>
        {pages.loading && <HistorySkeleton rows={2} />}
        <ContinuousLoadSentinel hasMore={pages.hasMore} count={pages.received} onMore={() => void loadMoreSessions()} />
      </>}
    </div>
    {createProjectOpen && <CreateProjectModal open onOpenChange={setCreateProjectOpen} onCreated={pid => {
      const created = projectGroups.find(pg => pg.projectId === pid);
      actions.onNewProjectChat(pid, created?.name || t('项目'));
    }} />}
  </>;
});

/** One list of rows. Memoized: `AnimatePresence` re-renders every row wrapper whenever it renders,
 *  so the list renders only when its rows, or the open row among them, change.
 *  `listKey` names the stableList the rows come from: a row reads its group from it when dropped. */
const RowList = memo(function RowList({ items, scopeKey, listKey, dragScopeRef, actions, activeChatId }: {
  items: ChatItem[]; scopeKey: string; listKey: string; dragScopeRef: ReturnType<typeof useRef<string | null>>;
  actions: SidebarProps; activeChatId: string | null;
}) {
  return <AnimatePresence initial={false} mode="popLayout">
    {items.map(item => <ChatSidebarItem key={item.id} item={item} groupOf={listGetter(listKey)} animateLayout={items.length <= LAYOUT_ANIM_MAX_ITEMS}
      scopeKey={scopeKey} dragScopeRef={dragScopeRef} actions={actions} active={item.id === activeChatId} />)}
  </AnimatePresence>;
});

function dayGroups(items: ChatItem[], waiting: (item: ChatItem) => boolean) {
  const groups = [
    { key: 'waiting', label: t('待处理'), items: [] as ChatItem[] },
    { key: 'pinned', label: t('置顶'), items: [] as ChatItem[] },
    { key: 'today', label: t('今天'), items: [] as ChatItem[] },
    { key: 'earlier', label: t('更早'), items: [] as ChatItem[] },
  ];
  for (const item of items) groups[waiting(item) ? 0 : item.pinned ? 1 : daysAgo(item.updatedAt) === 0 ? 2 : 3].items.push(item);
  const filled = groups.filter(group => group.items.length > 0).map(group => ({ ...group, items: stableList('day:' + group.key, group.items) }));
  // The first heading also carries the list menu, so an empty list keeps one.
  return filled.length ? filled : [groups[2]];
}

/** A heading that folds its rows. Folded groups keep showing the rows passed as children. */
function HistoryGroup({ label, collapsed, onCollapse, actions, children }: {
  label: string; collapsed: boolean; onCollapse: (collapsed: boolean) => void; actions?: ReactNode; children: ReactNode;
}) {
  return <section className={`jx-historyGroup${collapsed ? ' jx-historyGroup--collapsed' : ''}`} aria-label={label}>
    <div className="jx-historyGroupHeaderRow">
      <button type="button" className="jx-historyGroupHeader" aria-expanded={!collapsed} onClick={() => onCollapse(!collapsed)}>
        <span>{label}</span><ChevronRight className="jx-historyGroupCaret" aria-hidden="true" />
      </button>
      {actions && <div className="jx-historyActions">{actions}</div>}
    </div>
    <div className="jx-historyGroupList">{children}</div>
  </section>;
}

function GroupMenu({ label, items }: { label: string; items: MenuProps['items'] }) {
  return <Dropdown menu={{ items }} trigger={['click']} placement="bottomRight" classNames={{ root: 'jx-rowMenu' }}>
    <button type="button" className="jx-rowAction" aria-label={label}><Ellipsis /></button>
  </Dropdown>;
}
