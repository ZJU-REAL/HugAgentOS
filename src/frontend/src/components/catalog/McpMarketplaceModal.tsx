import { t } from '../../i18n';
import { MarketDialog } from './library';
import { useMcpMarket, type McpMarketOptions } from './useMcpMarket';

/** 在别的页面里从连接器市场安装。 */
export function McpMarketplaceModal({ open, onClose, canInstall, onInstalled }: Omit<McpMarketOptions, 'active' | 'open'> & { open: boolean; onClose: () => void }) {
  const source = useMcpMarket({ active: open, canInstall, onInstalled });
  return <MarketDialog open={open} title={t('连接器市场')} source={source} onClose={onClose} />;
}
