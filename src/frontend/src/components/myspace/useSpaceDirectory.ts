import { useCallback, useEffect, useRef, useState } from 'react';
import { message } from 'antd';
import { listSpaceEntries, listSpaceRoots, type SpacePage, type SpaceRoot } from './spaceFilesApi';

const FOCUS_REFRESH_MS = 30_000;
const PAGE_SIZE = 200;
const MAX_PAGE = 1000;

export function useSpaceDirectory(kind: 'personal' | 'team', query = '') {
  const keyword = query.trim();
  const [roots, setRoots] = useState<SpaceRoot[]>([]);
  const [selected, setSelected] = useState('');
  const [path, setPath] = useState('');
  const [page, setPage] = useState<SpacePage | null>(null);
  const [loading, setLoading] = useState(false);
  const [rootsLoaded, setRootsLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const [listingRevision, setListingRevision] = useState(0);
  const generation = useRef(0);
  const paginationAbort = useRef<AbortController | null>(null);
  const pendingPath = useRef<string | null>(null);
  const listed = useRef('');
  const loadedCount = useRef(0);
  const listedAt = useRef(0);

  const root = roots.find((i) => i.space_id === selected);
  const writable = root && root.permission !== 'view';
  const initializing = !error && (!rootsLoaded || (!!selected && !page));
  const reload = useCallback(() => setRevision((v) => v + 1), []);

  useEffect(() => {
    const refresh = () => {
      if (document.hidden || Date.now() - listedAt.current < FOCUS_REFRESH_MS) return;
      listedAt.current = Date.now();
      setListingRevision((v) => v + 1);
    };
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', refresh);
    return () => { window.removeEventListener('focus', refresh); document.removeEventListener('visibilitychange', refresh); };
  }, []);

  useEffect(() => {
    const abort = new AbortController();
    setError('');
    void listSpaceRoots(abort.signal).then((res) => {
      const visible = res.items.filter((i) => i.kind === kind);
      setRoots(visible);
      setSelected((v) => (visible.some((i) => i.space_id === v) ? v : visible[0]?.space_id ?? ''));
    }).catch((reason) => { if (!abort.signal.aborted) { setRoots([]); setSelected(''); setError(String(reason)); } })
      .finally(() => { if (!abort.signal.aborted) setRootsLoaded(true); });
    return () => abort.abort();
  }, [kind, revision]);

  useEffect(() => { setPath(pendingPath.current ?? ''); pendingPath.current = null; setPage(null); }, [selected]);
  const open = useCallback((space: string, next: string) => {
    if (space === selected) { setPath(next); return; }
    pendingPath.current = next; setSelected(space);
  }, [selected]);

  useEffect(() => {
    const abort = new AbortController();
    const current = ++generation.current;
    const listing = JSON.stringify([selected, path, keyword]);
    const same = listed.current === listing;
    if (!same) { setPage(null); loadedCount.current = 0; }
    listed.current = listing; listedAt.current = Date.now();
    const limit = same && loadedCount.current > PAGE_SIZE ? Math.min(loadedCount.current, MAX_PAGE) : undefined;
    setError('');
    if (!selected) { setLoading(false); return () => abort.abort(); }
    setLoading(true);
    const timer = setTimeout(() => {
      void listSpaceEntries(selected, path, undefined, abort.signal, keyword, limit).then((res) => {
        if (generation.current !== current) return;
        loadedCount.current = res.entries.length; setPage(res);
        setRoots((items) => items.map((i) => (i.space_id === selected ? res.space : i)));
        setError('');
      }).catch((reason) => { if (!abort.signal.aborted) setError(String(reason)); })
        .finally(() => { if (!abort.signal.aborted) setLoading(false); });
    }, keyword ? 250 : 0);
    return () => { clearTimeout(timer); abort.abort(); paginationAbort.current?.abort(); };
  }, [selected, path, revision, listingRevision, keyword]);

  async function perform(action: () => Promise<unknown>) {
    setBusy(true);
    try { await action(); } catch (reason) { void message.error(String(reason)); } finally { setBusy(false); reload(); }
  }
  async function loadMore() {
    if (loading || !page?.next_cursor) return;
    const current = generation.current;
    const abort = new AbortController();
    paginationAbort.current = abort; setLoading(true);
    try {
      const next = await listSpaceEntries(selected, path, page.next_cursor, abort.signal, keyword);
      if (!abort.signal.aborted && generation.current === current) {
        loadedCount.current += next.entries.length;
        setPage((v) => v && { ...next, entries: [...v.entries, ...next.entries] });
      }
    } catch (reason) { if (!abort.signal.aborted && generation.current === current) setError(String(reason)); }
    finally { if (!abort.signal.aborted && generation.current === current) setLoading(false); }
  }
  return { revision, roots, selected, open, path, setPath, page, loading, initializing, busy, error, root, writable, reload, perform, loadMore };
}
