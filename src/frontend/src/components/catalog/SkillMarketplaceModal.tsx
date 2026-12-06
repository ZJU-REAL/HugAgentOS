import { t } from '../../i18n';
import { MarketDialog } from './library';
import { useSkillMarket, type SkillMarketOptions } from './useSkillMarket';

/** 在别的页面里从技能市场安装。 */
export function SkillMarketplaceModal({ open, onClose, fetchers, onInstalled, scopeLabel }: Omit<SkillMarketOptions, 'active' | 'open'> & { open: boolean; onClose: () => void }) {
  const source = useSkillMarket({ active: open, fetchers, onInstalled, scopeLabel });
  return <MarketDialog open={open} title={t('技能市场')} source={source} onClose={onClose} />;
}
