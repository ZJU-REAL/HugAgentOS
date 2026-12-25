import { Bot, Plug, Puzzle, Zap, type LucideIcon } from 'lucide-react';
import { t } from '../../i18n';
import type { AbilityTabKey } from '../../types';

/**
 * 能力中心四类能力的唯一真源：侧边栏二级导航（`components/sidebar/items.ts`）和页面的 pane 顺序都用它。
 * 只放 key、文案与图标，侧边栏不应该反向依赖能力中心的组件。
 */
export const ABILITY_TABS: ReadonlyArray<{ key: AbilityTabKey; label: string; icon: LucideIcon }> = [
  { key: 'agents', label: t('智能体'), icon: Bot },
  { key: 'skills', label: t('技能'), icon: Zap },
  { key: 'mcp', label: t('连接器'), icon: Plug },
  { key: 'plugins', label: t('插件'), icon: Puzzle },
];
