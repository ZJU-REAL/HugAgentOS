import { t } from '../../i18n';
import { MarketDialog } from './library';
import { usePluginMarket, type PluginMarketOptions } from './usePluginMarket';

/** 在别的页面里从插件市场安装；装好不关，可以接着装。 */
export function PluginMarketplaceModal({ open, onClose, ...options }: Omit<PluginMarketOptions, 'active' | 'open'> & { open: boolean; onClose: () => void }) {
  const source = usePluginMarket({ active: open, ...options });
  return <MarketDialog open={open} title={t('插件市场')} source={source} onClose={onClose} />;
}
