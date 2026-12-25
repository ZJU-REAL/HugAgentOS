import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ChevronDown, ChevronUp, LoaderCircle, Search, X } from 'lucide-react';
import { t } from '../../../i18n';
import { IconButton } from '../../ui';
import { useCanvasPane, useCanvasPaneId } from '../useCanvasPane';
import { paneElements, useCanvasDocument, usePaneSurface, type FindHit, scrollIntoPane, type FindSource } from '../canvasDocument';
import { findTextMatches } from './textSearch';
import './CanvasFind.css';

const LISTED_HITS = 100;
const highlightsSupported = () => typeof Highlight !== 'undefined' && typeof CSS !== 'undefined' && 'highlights' in CSS;

function ownsShortcut(anchor: Element | null) {
  const { pane } = paneElements(anchor);
  if (!pane) return false;
  const active = document.activeElement;
  return pane.contains(active) || ((!active || active === document.body) && pane.matches(':hover'));
}

export function CanvasFind() {
  const paneId = useCanvasPaneId();
  const tabId = useCanvasPane((s) => s.activeTabId);
  const openSeq = useCanvasPane((s) => s.openSeq);
  const doc = useCanvasDocument(tabId);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [hits, setHits] = useState<FindHit[]>([]);
  const [current, setCurrent] = useState(0);
  const [searching, setSearching] = useState(false);
  const [paintTick, setPaintTick] = useState(0);
  const [focusRequest, setFocusRequest] = useState(0);
  const surface = usePaneSurface(buttonRef, open, `${tabId}:${openSeq}`);
  const body = surface?.body ?? null;
  const source = useMemo(() => doc?.find ?? (body ? domFindSource(body) : null), [doc, body]);
  const lastQuery = useRef('');

  const focusInput = useCallback(() => setFocusRequest((n) => n + 1), []);
  const mounted = open && !!surface;
  useEffect(() => { if (mounted) { inputRef.current?.focus(); inputRef.current?.select(); } }, [focusRequest, mounted]);
  const close = useCallback(() => { setOpen(false); requestAnimationFrame(() => buttonRef.current?.focus()); }, []);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey) || e.altKey || e.shiftKey || e.key.toLowerCase() !== 'f' || !ownsShortcut(buttonRef.current)) return;
      e.preventDefault(); e.stopImmediatePropagation(); setOpen(true); focusInput();
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [focusInput]);

  useEffect(() => {
    if (!open || !source) return;
    let cancelled = false, timer = 0;
    const run = (revealFirst: boolean) => {
      if (!query) { setHits([]); setCurrent(0); return; }
      setSearching(true);
      void source.search(query).then((found) => {
        if (cancelled) return;
        setSearching(false); setHits(found); setPaintTick((n) => n + 1);
        if (revealFirst) { setCurrent(0); void found[0]?.reveal(); }
        else setCurrent((i) => Math.min(i, Math.max(0, found.length - 1)));
      }).catch(() => { if (!cancelled) setSearching(false); });
    };
    run(lastQuery.current !== query);
    lastQuery.current = query;
    const unsubscribe = source.subscribe(() => { window.clearTimeout(timer); timer = window.setTimeout(() => run(false), 150); });
    return () => { cancelled = true; window.clearTimeout(timer); unsubscribe(); };
  }, [open, query, source]);

  useEffect(() => { if (!open) lastQuery.current = ''; }, [open]);

  useEffect(() => {
    if (!open || !hits.length) return;
    const ranges = hits.map((h) => h.range());
    const currentRange = ranges[current];
    if (!highlightsSupported()) {
      if (currentRange) { const sel = window.getSelection(); sel?.removeAllRanges(); sel?.addRange(currentRange); }
      return;
    }
    const allName = `jx-canvas-find-${paneId}`, curName = `jx-canvas-find-${paneId}-current`;
    CSS.highlights.set(allName, new Highlight(...ranges.filter((r): r is Range => !!r)));
    if (currentRange) CSS.highlights.set(curName, new Highlight(currentRange));
    return () => { CSS.highlights.delete(allName); CSS.highlights.delete(curName); };
  }, [current, hits, open, paneId, paintTick]);

  const goTo = (index: number) => { setCurrent(index); void hits[index].reveal().then(() => setPaintTick((n) => n + 1)); };
  const step = (delta: number) => { if (hits.length) goTo((current + delta + hits.length) % hits.length); };

  return (
    <>
      <IconButton ref={buttonRef} label={t('在文件中查找')} icon={<Search />} active={open} onClick={() => { setOpen(true); focusInput(); }} />
      {open && surface && createPortal(
        <div className="jx-dock jx-canvasFind" role="search" data-find-skip>
          <Search aria-hidden />
          <input className="jx-canvasFind-input" ref={inputRef} value={query} placeholder={t('查找')} aria-label={t('查找内容')} spellCheck={false}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') { e.preventDefault(); step(e.shiftKey ? -1 : 1); }
              if (e.key === 'Escape') { e.preventDefault(); close(); }
            }} />
          <span className="jx-canvasFind-count" role="status" aria-live="polite">
            {!query ? '' : searching && !hits.length ? <LoaderCircle className="jx-viewerState-spin" aria-label={t('正在查找…')} />
              : hits.length ? `${current + 1} / ${hits.length}` : t('无结果')}
          </span>
          <IconButton label={t('上一个')} icon={<ChevronUp />} disabled={!hits.length} onClick={() => step(-1)} />
          <IconButton label={t('下一个')} icon={<ChevronDown />} disabled={!hits.length} onClick={() => step(1)} />
          <IconButton label={t('关闭查找')} icon={<X />} onClick={close} />
        </div>,
        surface.dock,
      )}
      {open && surface && hits.length > 1 && createPortal(
        <ul className="jx-canvasPopover jx-canvasFind-results" aria-label={t('查找结果')} data-find-skip>
          {hits.slice(0, LISTED_HITS).map((hit, i) => (
            <li key={i}>
              <button type="button" className={i === current ? 'is-on' : ''} aria-current={i === current || undefined} onClick={() => goTo(i)}>
                <span>{hit.text}</span>{hit.page && <small>{hit.page}</small>}
              </button>
            </li>
          ))}
        </ul>,
        surface.pane,
      )}
    </>
  );
}

function domFindSource(root: HTMLElement): FindSource {
  return {
    search: async (query) => findTextMatches(root, query).map(({ range, text }) => ({ text, range: () => range, reveal: async () => scrollIntoPane(range) })),
    subscribe: (listener) => {
      const observer = new MutationObserver(listener);
      observer.observe(root, { childList: true, subtree: true, characterData: true });
      return () => observer.disconnect();
    },
  };
}
