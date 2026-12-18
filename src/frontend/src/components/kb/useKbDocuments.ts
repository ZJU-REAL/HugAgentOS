import { useCallback, useEffect, useState } from 'react';
import { getKBDocuments, getKBDocumentsWindow, type KBDocumentStatusCounts } from '../../api';
import { usePolling } from '../../hooks/usePolling';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import type { KBDocument } from '../../types';
import { isProcessingStatus, mapDocument, summarizePageStatuses } from './kbModel';
import { KB_PAGE_SIZE } from '../../constants/knowledge';

interface Listing { kbId: string; items: KBDocument[]; total: number; counts: KBDocumentStatusCounts }

/**
 * 一个知识库的文档列表。搜索发给后端，在全部文档里找；有文档正在读时每 5 秒刷新。
 * 手机上不分页：page 表示已加载几批，滚到底再加一批。
 */
export function useKbDocuments(kbId: string | null, search: string) {
  const isMobile = useIsMobileViewport();
  const [page, setPage] = useState(1);
  const [listing, setListing] = useState<Listing | null>(null);
  const [error, setError] = useState('');
  const scope = `${kbId}:${search}`;
  const [pageScope, setPageScope] = useState(scope);
  if (pageScope !== scope) { setPageScope(scope); setPage(1); }

  const load = useCallback(async (isCurrent: () => boolean = () => true) => {
    if (!kbId) return;
    await (isMobile ? getKBDocumentsWindow(kbId, page * KB_PAGE_SIZE, KB_PAGE_SIZE, search) : getKBDocuments(kbId, page, KB_PAGE_SIZE, search)).then(result => {
      if (!isCurrent()) return;
      const last = Math.max(1, Math.ceil(result.total / KB_PAGE_SIZE));
      if (page > last) { setPage(last); return; }
      const items = result.items.map(mapDocument);
      setListing({ kbId, items, total: result.total, counts: result.status_counts ?? summarizePageStatuses(items) });
      setError('');
    });
  }, [kbId, page, search, isMobile]);

  useEffect(() => {
    let active = true;
    load(() => active).catch(reason => { if (active) setError(reason instanceof Error ? reason.message : String(reason)); });
    return () => { active = false; };
  }, [load]);

  const current = listing?.kbId === kbId ? listing : null;
  usePolling(() => load().catch(() => undefined), { interval: 5000, enabled: !!current?.items.some(doc => isProcessingStatus(doc.indexing_status)) });

  return { documents: current?.items ?? [], total: current?.total ?? 0, counts: current?.counts ?? { indexed: 0, processing: 0, failed: 0 },
    loading: !!kbId && !current && !error, error, page, setPage, isMobile,
    reload: () => load().catch(reason => setError(reason instanceof Error ? reason.message : String(reason))) };
}
