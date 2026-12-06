import { getMarketplaceSkills, getMarketplaceSkillDetail, installMarketplaceSkill } from '../../../api';
import { useAuthStore } from '../../../stores';
import { SkillMarketplaceModal } from '../../catalog/SkillMarketplaceModal';
import { McpMarketplaceModal } from '../../catalog/McpMarketplaceModal';
import { PluginMarketplaceModal } from '../../catalog/PluginMarketplaceModal';
import { t } from '../../../i18n';
import { canInstallFromMarket } from '../../../utils/marketPermission';

export type CapabilityField = 'skill_ids' | 'mcp_ids' | 'plugin_ids';
const skillFetchers = {
  loadList: () => getMarketplaceSkills(),
  loadDetail: (slug: string) => getMarketplaceSkillDetail(slug),
  install: (slug: string, secrets?: Record<string, string>) => installMarketplaceSkill(slug, secrets),
};
const excludedPlugins = ['browser-automation'];

/** The market for one kind of capability; what is added there is bound to the agent at once. */
export function PersonalCapabilityMarkets({ market, onClose, onImported }: {
  market?: CapabilityField;
  onClose: () => void;
  onImported: (field: CapabilityField, id?: string) => void;
}) {
  const user = useAuthStore(state => state.authUser);
  const scopeLabel = t('添加后直接供智能体使用');
  if (market === 'skill_ids') return <SkillMarketplaceModal open onClose={onClose} fetchers={skillFetchers} scopeLabel={scopeLabel} onInstalled={result => onImported('skill_ids', result.id)} />;
  if (market === 'mcp_ids') return <McpMarketplaceModal open canInstall={canInstallFromMarket(user, 'mcp_ids')} onClose={onClose} onInstalled={result => onImported('mcp_ids', result.server_id)} />;
  if (market === 'plugin_ids') return <PluginMarketplaceModal open onClose={onClose} scopeLabel={scopeLabel} excludedSlugs={excludedPlugins} onInstalled={result => onImported('plugin_ids', result.install_id)} />;
  return null;
}
