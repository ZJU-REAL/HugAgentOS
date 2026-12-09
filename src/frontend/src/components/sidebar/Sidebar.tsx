import { useState } from 'react';
import { Layout } from 'antd';
import { MessageCircle, PanelLeft, Plus, Search } from 'lucide-react';
import { usePageConfig } from '../../hooks/usePageConfig';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import { t } from '../../i18n';
import { isConversationPath } from '../../routing/navigation';
import { usePanel } from '../../routing/usePanel';
import { useChatStore, useUIStore } from '../../stores';
import { useSidebarLayoutStore } from '../../stores/sidebarLayoutStore';
import type { PanelKey } from '../../types';
import { DesktopTitlebar } from '../desktop/titlebar/DesktopTitlebar';
import { desktopPlatform, type DesktopPlatform } from '../desktop/titlebar/platform';
import { isAutomationHistoryChat } from '../../utils/history';
import { ChatSidebar } from './ChatSidebar';
import { LAYOUT_ITEMS } from './items';
import { AbilityPages, ModulePages } from './ModulePages';
import { MoreModules } from './MoreModules';
import { NavGroup, NavItem, RailButton, SidebarHeader } from './navigation';
import { navigationKeyboard } from './navigationKeyboard';
import type { SidebarProps } from './sidebarTypes';
import { SidebarUtilities } from './SidebarUtilities';
import { useModuleBadges } from './useModuleBadges';
import { useModuleNavigation } from './useModuleNavigation';
import { listsSiblings, hasModulePages } from './moduleNavigation';

const isChatModule = (panel: PanelKey) => panel === 'chat' || panel === 'personal_agent';

/** Returning to conversations from a scheduled task opens an ordinary one, not the task's run. */
function openConversations(panel: PanelKey, actions: SidebarProps) {
  const chat = useChatStore.getState();
  if (panel === 'chat') return actions.onNewChat();
  if (panel !== 'automation' && !isAutomationHistoryChat(chat.store.chats[chat.currentChatId])) return actions.onSetPanel('chat');
  const hiddenTaskChat = panel === 'automation' && isConversationPath() ? chat.currentChatId : undefined;
  const ordinary = chat.store.order.find(id => id !== hiddenTaskChat && chat.store.chats[id] && !isAutomationHistoryChat(chat.store.chats[id]));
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
