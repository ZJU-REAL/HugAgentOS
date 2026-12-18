import type { InstalledPluginItem } from '../types';

export const AUTOMATION_PLUGIN_SLUG = 'automation';

interface AutomationPluginReference {
  id: string;
  name: string;
}

export function resolveAutomationPluginReference(
  installed: InstalledPluginItem[],
): AutomationPluginReference | null {
  const plugin = installed.find(
    (item) => item.slug === AUTOMATION_PLUGIN_SLUG && item.enabled !== false,
  );
  if (!plugin) return null;

  return {
    id: plugin.install_id,
    name: plugin.name,
  };
}
