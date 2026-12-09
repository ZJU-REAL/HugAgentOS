import type { PanelKey } from '../../types';
import { usePageConfigAll } from '../../hooks/usePageConfig';
import { t } from '../../i18n';
import { abilitySlug, useAbilityTab, useSettingsSection } from '../../routing/subPages';
import { AutomationSidebar } from '../automation/AutomationSidebar';
import { ABILITY_TABS } from '../catalog/abilityTabs';
import { MySpaceRail } from '../myspace/MySpaceRail';
import { useSettingsSections } from '../settings/sections';
import type { ModuleEntry } from './moduleNavigation';
import { NavItem } from './navigation';
import type { SidebarProps } from './sidebarTypes';

interface ModulePagesProps { panel: PanelKey; more: readonly ModuleEntry[]; actions: SidebarProps; onSelect: SidebarProps['onSetPanel'] }

/** Second-level navigation of the current module, shared by both sidebar layouts and the phone drawer. */
export function ModulePages({ panel, more, actions, onSelect }: ModulePagesProps) {
  if (panel === 'my_space') return <MySpaceRail />;
  if (panel === 'automation') return <AutomationSidebar actions={actions} />;
  if (panel === 'ability_center') return <nav className="jx-moduleCategories" aria-label={t('能力中心')}><AbilityPages onSelect={onSelect} /></nav>;
  if (panel === 'settings') return <SettingsPages onSelect={onSelect} />;
  return <nav className="jx-moduleCategories" aria-label={t('导航')}>
    {more.map(({ id, meta }) => <NavItem key={id} label={meta.label} icon={<meta.icon />} active={meta.targetPanel === panel} onClick={() => onSelect(meta.targetPanel)} />)}
  </nav>;
}

export function AbilityPages({ onSelect, sub, current = true }: { onSelect: SidebarProps['onSetPanel']; sub?: boolean; current?: boolean }) {
  const tab = useAbilityTab();
  const titles = usePageConfigAll().navigation.panel_titles;
  return <>{ABILITY_TABS.map(({ key, label, icon: Icon }) => <NavItem key={key} sub={sub} label={t(titles[key] || label)} icon={sub ? undefined : <Icon />}
    active={current && tab === key} onClick={() => onSelect('ability_center', abilitySlug(key))} />)}</>;
}

function SettingsPages({ onSelect }: { onSelect: SidebarProps['onSetPanel'] }) {
  const sections = useSettingsSections();
  const current = useSettingsSection(sections[0]?.id ?? '');
  return <nav className="jx-moduleCategories" aria-label={t('设置')}>
    {sections.map(({ id, label, icon }) => <NavItem key={id} label={label} icon={icon} active={id === current} onClick={() => onSelect('settings', id)} />)}
  </nav>;
}
