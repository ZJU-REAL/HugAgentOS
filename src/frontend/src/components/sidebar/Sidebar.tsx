import { useState, useRef, type KeyboardEvent } from 'react';
import { Layout, Dropdown } from 'antd';
import { MessageCircle, PanelLeft, Plus, Search, BookOpen, BotMessageSquare, Cloud, Share2, Star, Ellipsis } from 'lucide-react';
import { usePageConfig, usePageConfigAll } from '../../hooks/usePageConfig';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import { t } from '../../i18n';
import { isConversationPath } from '../../routing/navigation';
import { usePanel } from '../../routing/usePanel';
import { useChatStore, useUIStore, useEditionStore } from '../../stores';
import { useSidebarLayoutStore } from '../../stores/sidebarLayoutStore';
import type { PanelKey, ChatStore } from '../../types';
import { DesktopTitlebar } from '../desktop/titlebar/DesktopTitlebar';
import { desktopPlatform, type DesktopPlatform } from '../desktop/titlebar/platform';
import { firstOrdinaryChatId, isAutomationHistoryChat } from '../../utils/history';
import { ChatSidebar } from './ChatSidebar';
import { LAYOUT_ITEMS } from './items';
import { abilitySlug, useAbilityTab, useKbTab } from '../../routing/subPages';
import { AutomationSidebar } from '../automation/AutomationSidebar';
import { ABILITY_TABS } from '../catalog/abilityTabs';
import { usePersonalAgentName } from '../../personalAgentEdition';
import { useMySpaceStore } from '../../stores/mySpaceStore';
import { type ModuleEntry, moduleNavigation, listsSiblings, hasModulePages } from './moduleNavigation';
import { NavGroup, NavItem, RailButton, SidebarHeader } from './navigation';
import type { SidebarProps } from './sidebarTypes';
import { SidebarUtilities } from './SidebarUtilities';
import { useShallow } from 'zustand/react/shallow';
import { latestDayUnread, unreadResult, useTaskNotificationStore } from '../../stores/taskNotificationStore';
import { automationGroupKey } from '../automation/automationSidebarEntries';
import { useAuthStore } from '../../stores/authStore';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { type LayoutNavigation } from '../../utils/pageConfigDefaults';
import { DEFAULT_LAYOUT_NAVIGATION } from '../../constants/pageConfig';

const isChatModule = (panel: PanelKey) => panel === 'chat' || panel === 'personal_agent';

/** Returning to conversations from a scheduled task opens an ordinary one, not the task's run. */
function openConversations(panel: PanelKey, actions: SidebarProps) {
  const chat = useChatStore.getState();
  if (panel === 'chat') return actions.onNewChat();
  if (panel !== 'automation' && !isAutomationHistoryChat(chat.store.chats[chat.currentChatId])) return actions.onSetPanel('chat');
  const hiddenTaskChat = panel === 'automation' && isConversationPath() ? chat.currentChatId : undefined;
  const ordinary = firstOrdinaryChatId(chat.store, hiddenTaskChat);
  if (ordinary) actions.onSelectChat(ordinary); else actions.onNewChat();
}

export function Sidebar(actions: SidebarProps) {
  const layout = useSidebarLayoutStore(s => s.layout);
  const mobile = useIsMobileViewport();
  if (mobile) return <MobileSidebar {...actions} classic={layout === 'classic'} />;
  // On desktop the title row above the sidebar holds collapse and search (and on Windows the logo).
  const platform = desktopPlatform();
  return layout === 'classic' ? <ClassicSidebar {...actions} platform={platform} /> : <ModernSidebar {...actions} platform={platform} />;
}

type DesktopSidebarProps = SidebarProps & { platform: DesktopPlatform | null };

function useSidebar() {
  const panel = usePanel();
  const collapsed = useUIStore(s => s.siderCollapsed);
  const setCollapsed = useUIStore(s => s.setSiderCollapsed);
  const name = usePageConfig('branding.product_name', 'HugAgentOS');
  const logo = <img className="jx-sideLogo" src={usePageConfig('branding.logo_url', '/home/logo.svg')} alt="" />;
  const moduleTitle = listsSiblings(panel) ? t('更多') : LAYOUT_ITEMS[panel]?.label;
  return { panel, collapsed, setCollapsed, name, logo, moduleTitle, badges: useModuleBadges(), ...useModuleNavigation() };
}

/** A 52px rail of modules; the column beside it follows the current module. */
function ModernSidebar({ platform, ...actions }: DesktopSidebarProps) {
  const { panel, collapsed, setCollapsed, name, logo, moduleTitle, badges, primary, more } = useSidebar();
  const chat = isChatModule(panel);
  const hasColumn = chat || hasModulePages(panel, more);
  const title = chat ? name : moduleTitle;
  const select: SidebarProps['onSetPanel'] = (target, sub) => { actions.onSetPanel(target, sub); setCollapsed(false); };
  return <>
  {/* A module without a column has nothing to collapse; flipping the state would only carry over to the next module. */}
  {platform && <DesktopTitlebar platform={platform} canCollapse={hasColumn} />}
  <Layout.Sider width={300} collapsedWidth={52} collapsed={collapsed || !hasColumn} theme="light" className="jx-sider jx-moduleShell">
    <nav onKeyDown={navigationKeyboard} className="jx-moduleRail" aria-label={t('导航')}>
      <RailButton label={t('对话')} icon={platform === 'windows' ? <MessageCircle /> : logo} active={chat}
        onClick={() => { openConversations(panel, actions); setCollapsed(false); }} />
      {primary.map(({ id, meta }) => <RailButton key={id} label={meta.label} icon={<meta.icon />} active={panel === meta.targetPanel}
        unread={!!badges[id]} onClick={() => select(meta.targetPanel)} />)}
      <MoreModules entries={more} panel={panel} onSelect={select} />
      <SidebarUtilities onSetPanel={select} />
    </nav>
    {!collapsed && hasColumn && <aside className="jx-moduleSidebar" aria-label={title}>
      {!platform ? <SidebarHeader title={<strong>{title}</strong>} onCollapse={() => setCollapsed(true)} />
        : !chat && <SidebarHeader title={<strong>{title}</strong>} search={false} />}
      {chat ? <ChatSidebar actions={actions} /> : <ModulePages panel={panel} more={more} actions={actions} onSelect={select} />}
    </aside>}
  </Layout.Sider>
  </>;
}

/** Modules, projects and history in one column; most modules add a second column for their pages. */
function ClassicSidebar({ platform, ...actions }: DesktopSidebarProps) {
  const { panel, collapsed, setCollapsed, name, logo, moduleTitle, badges, primary, more } = useSidebar();
  const [pagesCollapsed, setPagesCollapsed] = useState(false);
  const select: SidebarProps['onSetPanel'] = (target, sub) => { actions.onSetPanel(target, sub); setPagesCollapsed(false); };
  // The ability categories already unfold inside the main column.
  const hasPages = hasModulePages(panel, more) && (panel !== 'ability_center' || collapsed);
  const PageIcon = LAYOUT_ITEMS[panel]?.icon;
  const pagesLabel = { title: moduleTitle ?? '' };
  return <>
    {platform && <DesktopTitlebar platform={platform} canCollapse />}
    <Layout.Sider width={256} collapsedWidth={52} collapsed={collapsed} theme="light" className="jx-sider jx-classicShell">
      {collapsed ? <nav className="jx-moduleRail" aria-label={t('导航')} onKeyDown={navigationKeyboard}>
        {platform !== 'windows' && <RailButton label={t('展开侧边栏并返回首页')} icon={logo} onClick={() => { setCollapsed(false); actions.onNewChat(); }} />}
        {!platform && <RailButton label={t('展开侧边栏')} icon={<PanelLeft />} onClick={() => setCollapsed(false)} />}
        <RailButton label={t('新建对话')} icon={<Plus />} onClick={actions.onNewChat} />
        {!platform && <RailButton label={t('搜索对话')} icon={<Search />} onClick={() => useUIStore.getState().openSearchModal()} />}
        <i className="jx-moduleRailGap" />
        {primary.map(({ id, meta }) => <RailButton key={id} label={meta.label} icon={<meta.icon />} active={panel === meta.targetPanel}
          unread={!!badges[id]} onClick={() => select(meta.targetPanel)} />)}
        <MoreModules entries={more} panel={panel} onSelect={select} />
        <SidebarUtilities onSetPanel={select} />
      </nav> : <aside className="jx-moduleSidebar" aria-label={t('导航')}>
        {!platform && <SidebarHeader onCollapse={() => setCollapsed(true)} title={
          <button type="button" className="jx-sideBrand" title={t('回到首页')} onClick={actions.onNewChat}>{logo}<strong>{name}</strong></button>} />}
        <ChatSidebar actions={actions} navigation={<ClassicModules onSelect={select} />} />
        <SidebarUtilities onSetPanel={select} expanded />
      </aside>}
    </Layout.Sider>
    {hasPages && <Layout.Sider width={208} collapsedWidth={52} collapsed={pagesCollapsed} theme="light"
      className="jx-classicModuleShell" aria-label={moduleTitle}>
      {pagesCollapsed
        ? <div className="jx-moduleRail"><RailButton label={t('展开“{title}”', pagesLabel)} icon={PageIcon ? <PageIcon /> : <PanelLeft />} onClick={() => setPagesCollapsed(false)} /></div>
        : <aside className="jx-moduleSidebar">
          <SidebarHeader title={<strong>{moduleTitle}</strong>} search={false} collapseLabel={t('收起“{title}”', pagesLabel)} onCollapse={() => setPagesCollapsed(true)} />
          <ModulePages panel={panel} more={more} actions={actions} onSelect={select} />
        </aside>}
    </Layout.Sider>}
  </>;
}

function ClassicModules({ onSelect }: { onSelect: SidebarProps['onSetPanel'] }) {
  const { panel, badges, primary, more } = useSidebar();
  return <nav className="jx-classicNav" aria-label={t('应用导航')} onKeyDown={navigationKeyboard}>
    {primary.map(({ id, meta }) => {
      const active = panel === meta.targetPanel;
      return id === 'ability_center'
        ? <NavGroup key={id} label={meta.label} icon={<meta.icon />} active={active} onOpen={() => onSelect(meta.targetPanel)}>
          <AbilityPages sub current={active} onSelect={onSelect} />
        </NavGroup>
        : <NavItem key={id} label={meta.label} icon={<meta.icon />} active={active} onClick={() => onSelect(meta.targetPanel)}
          end={badges[id] ? <span className="jx-navCount">{badges[id]}</span> : undefined} />;
    })}
    <MoreModules entries={more} panel={panel} onSelect={onSelect} expanded />
  </nav>;
}

/** The phone drawer: modules first, the current module's pages, then conversations. */
function MobileSidebar({ classic, ...actions }: SidebarProps & { classic: boolean }) {
  const { panel, collapsed, setCollapsed, name, logo, badges, primary, more } = useSidebar();
  const select = actions.onSetPanel;
  const pages = !isChatModule(panel) && hasModulePages(panel, more) && !(classic && panel === 'ability_center');
  return <Layout.Sider width={320} collapsedWidth={0} collapsed={collapsed} theme="light" className={`jx-sider ${classic ? 'jx-classicShell' : 'jx-moduleShell'}`}>
    <aside className="jx-moduleSidebar" aria-label={t('导航')}>
      <SidebarHeader onCollapse={() => setCollapsed(true)} title={
        <button type="button" className="jx-sideBrand" aria-label={t('对话')} onClick={() => openConversations(panel, actions)}>{logo}<strong>{name}</strong></button>} />
      {!classic && <nav className="jx-moduleRail" aria-label={t('导航')}>
        {primary.map(({ id, meta }) => <RailButton key={id} label={meta.label} icon={<meta.icon />} active={panel === meta.targetPanel}
          unread={!!badges[id]} onClick={() => select(meta.targetPanel)} />)}
        <MoreModules entries={more} panel={panel} onSelect={select} />
      </nav>}
      <ChatSidebar actions={actions} navigation={classic && <ClassicModules onSelect={select} />}>
        {pages && <div className="jx-drawerPages"><ModulePages panel={panel} more={more} actions={actions} onSelect={select} /></div>}
      </ChatSidebar>
      <SidebarUtilities onSetPanel={select} expanded />
    </aside>
  </Layout.Sider>;
}

interface ModulePagesProps { panel: PanelKey; more: readonly ModuleEntry[]; actions: SidebarProps; onSelect: SidebarProps['onSetPanel'] }

/** Second-level navigation of the current module, shared by both sidebar layouts and the phone drawer. */
function ModulePages({ panel, more, actions, onSelect }: ModulePagesProps) {
  if (panel === 'my_space') return <MySpaceRail />;
  if (panel === 'automation') return <AutomationSidebar actions={actions} />;
  if (panel === 'ability_center') return <nav className="jx-moduleCategories" aria-label={t('能力中心')}><AbilityPages onSelect={onSelect} /></nav>;
  return <nav className="jx-moduleCategories" aria-label={t('导航')}>
    {more.map(({ id, meta }) => <NavItem key={id} label={meta.label} icon={<meta.icon />} active={meta.targetPanel === panel} onClick={() => onSelect(meta.targetPanel)} />)}
  </nav>;
}

function AbilityPages({ onSelect, sub, current = true }: { onSelect: SidebarProps['onSetPanel']; sub?: boolean; current?: boolean }) {
  const tab = useAbilityTab();
  const titles = usePageConfigAll().navigation.panel_titles;
  return <>{ABILITY_TABS.map(({ key, label, icon: Icon }) => <NavItem key={key} sub={sub} label={t(titles[key] || label)} icon={sub ? undefined : <Icon />}
    active={current && tab === key} onClick={() => onSelect('ability_center', abilitySlug(key))} />)}</>;
}

function MoreModules({ entries, panel, onSelect, expanded = false }: {
  entries: readonly ModuleEntry[]; panel: PanelKey; onSelect: SidebarProps['onSetPanel']; expanded?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const badges = useModuleBadges();
  const mobile = useIsMobileViewport();
  const unread = entries.reduce((sum, { id }) => sum + (badges[id] ?? 0), 0);
  if (!entries.length) return null;
  const active = entries.some(entry => entry.meta.targetPanel === panel);
  return <Dropdown open={open} onOpenChange={visible => {
    setOpen(visible);
    if (!visible) requestAnimationFrame(() => trigger.current?.focus());
  }} classNames={{ root: 'jx-moreModulesMenu' }} autoFocus trigger={['click']} placement="bottomLeft"
    // Beside the rail there is room to the right; inside a column the menu drops below its row.
    align={expanded || mobile ? undefined : { points: ['tl', 'tr'], offset: [6, 0] }}
    popupRender={menu => <div onKeyDownCapture={event => {
      if (event.key === 'Escape') {
        event.preventDefault(); event.stopPropagation(); setOpen(false); trigger.current?.focus();
      }
    }}>{menu}</div>}
    menu={{ selectable: true, selectedKeys: [panel], items: entries.map(({ id, meta }) => ({
      key: id, label: meta.label, icon: <meta.icon />, extra: badges[id] || undefined,
      onClick: () => { setOpen(false); onSelect(meta.targetPanel); },
    })) }}>
    <button ref={trigger} type="button" className={`${expanded ? 'jx-navItem' : 'jx-moduleButton'}${active ? ' active' : ''}`}
      aria-label={t('更多')} aria-haspopup="menu" aria-expanded={open} onKeyDown={event => {
        if (['Enter', ' ', 'ArrowDown'].includes(event.key)) {
          event.preventDefault(); event.stopPropagation(); setOpen(true);
        }
      }}>
      <Ellipsis aria-hidden="true" />
      <span className={expanded ? 'jx-navItemLabel' : 'jx-moduleButtonLabel'}>{t('更多')}</span>
      {unread > 0 && (expanded ? <span className="jx-navCount">{unread}</span> : <i className="jx-navDot" />)}
    </button>
  </Dropdown>;
}

function navigationKeyboard(event: KeyboardEvent<HTMLElement>) {
  if (event.altKey || event.ctrlKey || event.metaKey || !['ArrowUp','ArrowDown','Home','End'].includes(event.key)) return;
  const buttons = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)')];
  if (!buttons.length) return;
  const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
  if (index < 0) return;
  event.preventDefault();
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 :
    event.key === 'ArrowDown' ? (index + 1) % buttons.length : (index + buttons.length - 1) % buttons.length;
  buttons[next].focus();
}

function useModuleNavigation() {
  const user = useAuthStore(s => s.authUser);
  const localOnly = useDeploymentModeStore(s => s.provisionMode === 'local_only');
  const layout = useSidebarLayoutStore(s => s.layout);
  const config = usePageConfig<LayoutNavigation>(`navigation.layouts.${layout}`, DEFAULT_LAYOUT_NAVIGATION);
  return moduleNavigation(config, {
    capabilities: { lab_enabled: user?.lab_enabled !== false, sites_enabled: user?.sites_enabled !== false }, localOnly,
    automationAllowed: !Array.isArray(user?.allowed_apps) || user.allowed_apps.includes('automation'),
  });
}

function MySpaceRail() {
  const tab = useMySpaceStore(s => s.tab);
  const setTab = useMySpaceStore(s => s.setTab);
  const assetScope = useMySpaceStore(s => s.assetScope);
  const setAssetScope = useMySpaceStore(s => s.setAssetScope);
  const openSearch = useMySpaceStore(s => s.openSearch);
  const kbTab = useKbTab();
  const multiTenancy = useEditionStore(s => (s.loaded ? !!s.features.multi_tenancy : true));
  const isCE = useEditionStore(s => s.edition === 'ce');
  const agentName = usePersonalAgentName();
  const folder = (scope: typeof assetScope, label: string) => <NavItem sub label={label} active={tab === 'assets' && assetScope === scope}
    onClick={() => { setAssetScope(scope); setTab('assets'); }} />;
  const knowledge = (scope: typeof kbTab, label: string) => <NavItem sub label={label} active={tab === 'kb' && kbTab === scope}
    onClick={() => setTab('kb', scope)} />;

  return <nav className="jx-moduleCategories jx-spaceNavigation" aria-label={t('我的空间')}>
    <NavItem label={t('搜索')} icon={<Search />} onClick={openSearch} />
    <NavGroup label={t('云文档')} icon={<Cloud />} active={tab === 'assets'} onOpen={() => setTab('assets')}>
      {folder('personal', t('个人文件夹'))}
      {multiTenancy && folder('team', t('团队文件夹'))}
    </NavGroup>
    <NavGroup label={t('知识库')} icon={<BookOpen />} active={tab === 'kb'} onOpen={() => setTab('kb')}>
      {!isCE && knowledge('public', t('公共知识库'))}
      {knowledge('private', t('私有知识库'))}
    </NavGroup>
    <NavItem label={t('会话收藏')} icon={<Star />} active={tab === 'favorites'} onClick={() => setTab('favorites')} />
    <NavItem label={t('分享记录')} icon={<Share2 />} active={tab === 'shares'} onClick={() => setTab('shares')} />
    {agentName && <NavItem label={agentName} icon={<BotMessageSquare />} active={tab === 'agent'} onClick={() => setTab('agent')} />}
  </nav>;
}

function useModuleBadges(): Partial<Record<string, number>> {
  return { automation: useAutomationUnreadCount() };
}

let cached: { store: ChatStore | null; groups: string[][] } = { store: null, groups: [] };
function runGroups(store: ChatStore): string[][] {
  if (cached.store === store) return cached.groups;
  const groups = new Map<string, string[]>();
  for (const id of store.order) {
    const chat = store.chats[id];
    const key = chat && automationGroupKey(chat);
    if (!key) continue;
    const ids = groups.get(key);
    if (ids) ids.push(id); else groups.set(key, [id]);
  }
  cached = { store, groups: [...groups.values()] };
  return cached.groups;
}

/** Scheduled tasks with a run result the user has not read, for the 定时任务 module badge.
 *  It reads the same reminders as the task list's dots, so opening a run clears both. */
function useAutomationUnreadCount(): number {
  // Joined ids stay equal while chats only stream messages, so the badge does not re-render then.
  const groups = useChatStore(useShallow(s => runGroups(s.store).map(ids => ids.join(' '))));
  // Counted inside the selector: a reminder poll re-renders the sidebar only when the count changes.
  return useTaskNotificationStore(s => groups.filter(group => latestDayUnread(group.split(' ')
    .flatMap(id => s.notices['chat:' + id] ?? [])
    // As in the task list: a journal pause is not a result, and does not set the latest day.
    .filter(n => n.status !== 'waiting')).some(unreadResult)).length);
}
