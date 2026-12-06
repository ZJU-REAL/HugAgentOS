import { t } from '../../i18n';
import { MarketDialog } from '../catalog/library';
import { useAgentMarket, type AgentMarketOptions } from './useAgentMarket';

/** 在别的页面里从智能体市场安装。 */
export function AgentMarketplaceModal({ open, onClose, fetchers, onInstalled, scopeLabel }: Omit<AgentMarketOptions, 'active' | 'open'> & { open: boolean; onClose: () => void }) {
  const source = useAgentMarket({ active: open, fetchers, onInstalled, scopeLabel });
  return <MarketDialog open={open} title={t('智能体市场')} source={source} onClose={onClose} />;
}
