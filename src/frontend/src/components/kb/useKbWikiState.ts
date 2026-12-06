import { useEffect, useState } from 'react';
import { getKBWikiStatus, getWikiCapability, getWikiStats } from '../../api';
import { usePolling } from '../../hooks/usePolling';
import type { KBItem } from '../../types';

interface WikiState { kbId: string; pages: number; generating: boolean }

// 部署是否支持 Wiki 不会在页面打开期间变化：只问一次，失败了下次再问。
let capability: Promise<boolean> | null = null;
const wikiSupported = () => capability ??= getWikiCapability().then(value => !!value.supports_wiki, error => { capability = null; throw error; });

/** 这个库有没有 Wiki、是不是正在整理。还没问到后端时是 null，不当成「没有」。 */
export function useKbWikiState(item: KBItem | null) {
  const [supported, setSupported] = useState(false);
  const [state, setState] = useState<WikiState | null>(null);
  const [revision, setRevision] = useState(0);
  const kbId = item?.id;
  const capable = supported && !!item?.capabilities?.wiki;
  const local = item?.source === 'local';
  useEffect(() => {
    let active = true;
    wikiSupported().then(value => { if (active) setSupported(value); }, () => undefined);
    return () => { active = false; };
  }, []);
  useEffect(() => {
    if (!kbId || !capable) return;
    let active = true;
    void Promise.allSettled([getWikiStats(kbId), local ? getKBWikiStatus(kbId) : null]).then(([stats, status]) => {
      // 失败时保留上一次已知值，绝不清零——清零会让已经有上百页的库退回「还没整理」
      if (active) setState(value => ({ kbId,
        pages: stats.status === 'fulfilled' ? stats.value.total_pages || 0 : value?.kbId === kbId ? value.pages : 0,
        generating: status.status === 'fulfilled' ? !!status.value?.generating : value?.kbId === kbId && value.generating }));
    });
    return () => { active = false; };
  }, [kbId, capable, local, revision]);
  const current = capable && state?.kbId === kbId ? state : null;
  const refresh = () => setRevision(value => value + 1);
  usePolling(refresh, { interval: 10000, enabled: !!current?.generating });
  return { wiki: current, refresh };
}
