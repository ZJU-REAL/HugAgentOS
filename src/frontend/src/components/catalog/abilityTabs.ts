import { Bot, Plug, Puzzle, Zap, type LucideIcon } from 'lucide-react';
import { t } from '../../i18n';
import type { AbilityTabKey } from '../../types';

/**
 * 能力中心的四类能力，**唯一真源**。
 *
 * 两处消费同一张表，避免类别列表在导航与页面之间分叉：
 * - `components/sidebar/items.ts` → `LAYOUT_ITEMS.ability_center.children`（侧边栏二级导航 / 用户菜单子菜单）
 * - `components/catalog/AbilityCenterPage.tsx` → 四个 pane 的渲染顺序
 *
 * 只放 key、文案与图标，不放 JSX：`items.ts` 属于侧边栏基础设施，不应该反向依赖能力中心的组件。
 * pane 的映射留在 `AbilityCenterPage` 里，用 `Record<AbilityTabKey, …>` 拿到穷尽性检查。
 */
export const ABILITY_TABS: ReadonlyArray<{ key: AbilityTabKey; label: string; icon: LucideIcon }> = [
  { key: 'agents', label: t('智能体'), icon: Bot },
  { key: 'skills', label: t('技能'), icon: Zap },
  { key: 'mcp', label: t('连接器'), icon: Plug },
  { key: 'plugins', label: t('插件'), icon: Puzzle },
];

/**
 * 类别默认名——同时供两处使用，保证「左侧导航」与「右侧页面标题」不再各写一套
 * （历史上导航与页面标题各写一套，出现过同一类能力两个叫法的情况）：
 * - 侧边栏二级导航直接用 `ABILITY_TABS[].label`；
 * - 各能力页把它作为 `usePanelHeader(panel, { title })` 的 fallback。
 *
 * 管理后台改了页面标题时，侧边栏会通过 `navigation.panel_titles.<key>` 一起跟着变
 * （见 Sidebar 里的 abilityTabLabel）。
 */
export const ABILITY_TAB_TITLE: Record<AbilityTabKey, string> = {
  agents: '智能体',
  skills: '技能',
  mcp: '连接器',
  plugins: '插件',
};
