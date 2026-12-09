import { Blocks, CalendarClock, FlaskConical, FolderKanban, Globe, HardDrive, LayoutGrid, Settings, type LucideIcon } from 'lucide-react';
import type { PanelKey } from '../../types';
import { t } from '../../i18n';

/** Account capabilities that gate a whole module. */
export type ModuleCapability = 'lab_enabled' | 'sites_enabled';

export interface LayoutItemMeta {
  label: string;
  icon: LucideIcon;
  targetPanel: PanelKey;
  /** Shown only to users whose account has this capability (`auth/me` flag, on unless set to false). */
  requiresCapability?: ModuleCapability;
}

/** Shell modules the administrator can place in the sidebar, plus settings. */
export const LAYOUT_ITEMS: Record<string, LayoutItemMeta> = {
  ability_center: { label: t('能力中心'), icon: Blocks, targetPanel: 'ability_center' },
  app_center: { label: t('应用中心'), icon: LayoutGrid, targetPanel: 'app_center' },
  automation: { label: t('定时任务'), icon: CalendarClock, targetPanel: 'automation' },
  sites: { label: t('站点'), icon: Globe, targetPanel: 'sites', requiresCapability: 'sites_enabled' },
  projects: { label: t('项目'), icon: FolderKanban, targetPanel: 'projects' },
  my_space: { label: t('我的空间'), icon: HardDrive, targetPanel: 'my_space' },
  settings: { label: t('设置'), icon: Settings, targetPanel: 'settings' },
  lab: { label: t('实验室'), icon: FlaskConical, targetPanel: 'lab', requiresCapability: 'lab_enabled' },
};
