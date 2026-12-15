import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { message } from 'antd';
import { getMcpMarketItems, installMcpMarketItem } from '../../api';
import { t } from '../../i18n';
import type { McpMarketItem } from '../../types';
import { useMarketItems, type MarketSource } from './library';
import { McpIcon } from './McpIcon';
import { mcpNeedsSetup, systemProvided } from './mcpSetup';
import { McpMarketDetail } from './McpMarketDetail';

export interface McpMarketOptions {
  active: boolean;
  canInstall: boolean;
  onInstalled?: (result: { server_id?: string; action?: string }) => void;
  open?: (item: McpMarketItem) => (() => void) | undefined;
}

// 没装的在前，系统统一提供的最后
const rank = (item: McpMarketItem) => (systemProvided(item) ? 2 : item.installed ? 1 : 0);
const loadItems = async () => [...((await getMcpMarketItems()).items || [])].sort((a, b) => rank(a) - rank(b));

/** 连接器市场的数据和详情。 */
export function useMcpMarket({ active, canInstall, onInstalled, open }: McpMarketOptions): MarketSource {
  const { items, setItems, loading, error, reload } = useMarketItems(active, loadItems, t('连接器市场没有加载出来'));
  const [busy, setBusy] = useState('');
  const [asking, setAsking] = useState('');

  const done = useCallback((item: McpMarketItem, result: { server_id?: string; action?: string; system_provided?: boolean }) => {
    message.success(result.action === 'installed' ? t('“{name}”已安装', { name: item.display_name }) : item.credentials_managed_by_admin ? t('“{name}”已重新安装', { name: item.display_name }) : t('“{name}”的凭据已更新', { name: item.display_name }));
    setItems(current => current.map(row => (row.slug === item.slug ? { ...row, installed: true, system_provided: row.system_provided || !!result.system_provided } : row)));
    setAsking('');
    onInstalled?.(result);
  }, [onInstalled, setItems]);

  const start = async (item: McpMarketItem) => {
    if (item.installed || mcpNeedsSetup(item)) { setAsking(item.slug); return; }
    setBusy(item.slug);
    try { done(item, await installMcpMarketItem(item.slug, {}, item.auth_config?.default_method)); }
    catch (reason) { message.error((reason as Error).message || t('安装失败')); }
    finally { setBusy(''); }
  };
  const installable = useCallback((item: McpMarketItem) => canInstall && item.status === 'active' && !systemProvided(item), [canInstall]);
  // 行上的「安装」总是调到最新的 start；清单只在数据或安装状态变化时重建，搜索时分组才能复用
  const latestStart = useRef(start);
  useEffect(() => { latestStart.current = start; });
  const entries = useMemo(() => items.map(item => ({
    id: item.slug, name: item.display_name, category: item.category, keywords: `${item.description} ${item.tags.join(' ')} ${item.publisher_name}`,
    icon: <McpIcon id={item.slug} icon={item.icon} name={item.display_name} />, installed: item.installed || systemProvided(item),
    note: item.status === 'active' ? undefined : t('暂停安装'), installing: busy === item.slug, install: installable(item) ? () => void latestStart.current(item) : undefined,
  })), [items, busy, installable]);

  return {
    loading, error, reload, entries,
    detail: slug => {
      const item = items.find(row => row.slug === slug);
      return item ? <McpMarketDetail key={slug} item={item} busy={busy === slug} asking={asking === slug} installable={installable(item)} canInstall={canInstall}
        open={item.installed || systemProvided(item) ? open?.(item) : undefined}
        onStart={() => void start(item)} onDone={result => done(item, result)} onCancel={() => setAsking('')} /> : null;
    },
  };
}
