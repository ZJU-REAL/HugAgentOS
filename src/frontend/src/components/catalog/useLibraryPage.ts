import { useState } from 'react';
import { useCatalogStore } from '../../stores/catalogStore';

export type LibraryTab = 'installed' | 'market';

/** 四个能力页共有的页内状态：在看已安装还是市场、搜索词。重新进入能力中心时回到已安装。 */
export function useLibraryPage() {
  const entry = useCatalogStore(state => state.panelEntryNonce);
  const [tab, setTab] = useState<LibraryTab>('installed');
  const [query, setQuery] = useState('');
  const [seen, setSeen] = useState(entry);
  if (seen !== entry) { setSeen(entry); setTab('installed'); setQuery(''); }
  return { tab, setTab, query, setQuery };
}
