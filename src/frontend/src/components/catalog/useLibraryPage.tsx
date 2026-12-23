import { useState } from 'react';
import { Button, Segmented } from 'antd';
import { t } from '../../i18n';
import { useCatalogStore } from '../../stores/catalogStore';
import { useLibrarySelection, useMarketGroups, type LibraryGroup, type LibraryRow, type MarketSource } from './library';
import { searchGroups } from './library/selection';
import type { useDeviceCapability } from './useDeviceCapability';

type LibraryTab = 'installed' | 'market';

/** 四个能力页共有的页内状态：在看已安装还是市场、搜索词、正在做的事。重新进入能力中心时回到已安装。 */
export function useLibraryPage<Kind extends string>() {
  const entry = useCatalogStore(state => state.panelEntryNonce);
  const [tab, setTab] = useState<LibraryTab>('installed');
  const [query, setQuery] = useState('');
  const [task, setTask] = useState<{ id: string; kind: Kind } | null>(null);
  const [seen, setSeen] = useState(entry);
  if (seen !== entry) { setSeen(entry); setTab('installed'); setQuery(''); }
  return { inMarket: tab === 'market', setTab, query, setQuery, needle: query.trim().toLowerCase(), task, setTask };
}

/** 把已安装和市场合成一份清单；libraryProps 是 CapabilityLibrary 的公共属性。正在做的事换一项就结束。 */
export function useLibraryView<Kind extends string>({ inMarket, setTab, query, setQuery, needle, task, setTask }: ReturnType<typeof useLibraryPage<Kind>>, installed: LibraryGroup[], loading: boolean, market: MarketSource, canInstall: boolean) {
  const { groups: marketGroups, filter } = useMarketGroups(market, query);
  const groups = inMarket ? marketGroups : searchGroups(installed, marketGroups, needle);
  const selection = useLibrarySelection(groups);
  if (task && task.id !== selection.id) setTask(null);
  const begin = (id: string, kind: Kind) => { selection.select(id); setTask({ id, kind }); };
  return {
    selection, begin,
    doing: task && task.id === selection.id ? task.kind : undefined,
    openInstalled: (id: string, kind?: Kind) => { setTab('installed'); setQuery(''); if (kind) begin(id, kind); else selection.select(id); },
    marketDetail: () => selection.id && market.detail(selection.id.replace(/^market:/, '')),
    libraryProps: {
      groups, selection, loading: inMarket ? market.loading : loading, error: inMarket ? market.error : null, onRetry: () => void market.reload(),
      search: { value: query, onChange: setQuery }, filter: inMarket && filter,
      tabs: canInstall && <Segmented<LibraryTab> value={inMarket ? 'market' : 'installed'} onChange={next => { setTab(next); selection.close(); }} options={[{ value: 'installed', label: t('已安装') }, { value: 'market', label: t('市场') }]} />,
    },
  };
}

/** 本机改过的能力在清单里的状态和「提交」按钮。 */
export const deviceRow = ({ note, installId }: ReturnType<ReturnType<typeof useDeviceCapability>>, onSubmit: () => void): Pick<LibraryRow, 'note' | 'action'> => ({
  note, action: installId ? <Button size="small" onClick={onSubmit}>{t('提交')}</Button> : undefined,
});
