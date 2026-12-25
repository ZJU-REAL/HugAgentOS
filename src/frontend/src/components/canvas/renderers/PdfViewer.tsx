import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { TextContent } from 'pdfjs-dist/types/src/display/api';
import { t } from '../../../i18n';
import { useCanvasZoomTarget } from '../canvasZoom';
import { scrollIntoPane, useRegisterCanvasDocument, useReportCanvasPages, type CanvasDocument, type FindHit, type OutlineNode } from '../canvasDocument';
import { findOffsets, findTextMatches, lineAt } from '../find/textSearch';
import { openPdfDocument, type PdfDocument, type PdfJsModule } from './pdfjs';
import { ViewerLoading } from '../../file/viewer';
import { useCanvasPane } from '../useCanvasPane';
import { previewErrorMessage } from './previewError';
import './PdfViewer.css';
import { MAX_FIND_HITS } from '../../../constants/chat';

const CSS_UNITS = 96 / 72;
const MAX_CANVAS_PIXELS = 16_777_216;
const THUMB_WIDTH = 128;

interface PageSize { width: number; height: number }

class PdfSession {
  private texts = new Map<number, Promise<TextContent>>();
  private strings = new Map<number, Promise<string>>();
  private layers = new Map<number, HTMLElement>();
  private rangeCache = new Map<string, Range[]>();
  private listeners = new Set<() => void>();
  private waiters = new Map<number, Array<() => void>>();
  readonly lib: PdfJsModule;
  readonly doc: PdfDocument;
  readonly scrollToPage: (index: number, offsetY?: number) => void;
  readonly locate: (index: number, offsetY: number) => number | null;

  constructor(
    lib: PdfJsModule, doc: PdfDocument,
    scrollToPage: (index: number, offsetY?: number) => void,
    locate: (index: number, offsetY: number) => number | null,
  ) {
    this.lib = lib; this.doc = doc; this.scrollToPage = scrollToPage; this.locate = locate;
  }

  textContent(index: number): Promise<TextContent> {
    let entry = this.texts.get(index);
    if (!entry) {
      entry = this.doc.getPage(index + 1).then((p) => p.getTextContent());
      entry.catch(() => this.texts.delete(index));
      this.texts.set(index, entry);
    }
    return entry;
  }

  pageText(index: number): Promise<string> {
    let entry = this.strings.get(index);
    if (!entry) {
      entry = this.textContent(index)
        .then((c) => c.items.map((item) => ('str' in item ? item.str + (item.hasEOL ? '\n' : '') : '')).join(''))
        .catch(() => { this.strings.delete(index); return ''; });
      this.strings.set(index, entry);
    }
    return entry;
  }

  setLayer(index: number, layer: HTMLElement | null) {
    if (layer) this.layers.set(index, layer); else this.layers.delete(index);
    this.rangeCache.clear();
    if (layer) {
      this.waiters.get(index)?.forEach((resolve) => resolve());
      this.waiters.delete(index);
    }
    this.listeners.forEach((l) => l());
  }

  private layerRanges(index: number, query: string): Range[] {
    const layer = this.layers.get(index);
    if (!layer) return [];
    const key = `${index}\u0000${query}`;
    let ranges = this.rangeCache.get(key);
    if (!ranges) {
      ranges = findTextMatches(layer, query).map((m) => m.range);
      this.rangeCache.set(key, ranges);
    }
    return ranges;
  }

  private waitForLayer(index: number): Promise<void> {
    if (this.layers.has(index)) return Promise.resolve();
    return new Promise((resolve) => {
      const done = () => resolve();
      this.waiters.set(index, [...(this.waiters.get(index) ?? []), done]);
      window.setTimeout(done, 3000);
    });
  }

  readonly find = {
    search: async (query: string): Promise<FindHit[]> => {
      const pages = Array.from({ length: this.doc.numPages }, (_, i) => i);
      const texts = await Promise.all(pages.map((i) => this.pageText(i)));
      const hits: FindHit[] = [];
      for (const index of pages) {
        findOffsets(texts[index], query, MAX_FIND_HITS - hits.length).forEach((offset, k) => {
          hits.push({
            text: lineAt(texts[index], offset),
            page: index + 1,
            range: () => this.layerRanges(index, query)[k] ?? null,
            reveal: async () => {
              if (!this.layers.has(index)) this.scrollToPage(index);
              await this.waitForLayer(index);
              const range = this.layerRanges(index, query)[k];
              if (range) scrollIntoPane(range);
            },
          });
        });
        if (hits.length >= MAX_FIND_HITS) break;
      }
      return hits;
    },
    subscribe: (listener: () => void) => { this.listeners.add(listener); return () => { this.listeners.delete(listener); }; },
  };

  async outline(): Promise<OutlineNode[]> {
    const items = await this.doc.getOutline();
    let seq = 0;
    const place = async (dest: string | unknown[] | null): Promise<{ page: number; y: number } | null> => {
      const explicit = typeof dest === 'string' ? await this.doc.getDestination(dest).catch(() => null) : dest;
      if (!Array.isArray(explicit) || !explicit.length) return null;
      const [ref, mode, ...args] = explicit as [unknown, { name?: string } | undefined, ...unknown[]];
      const page = typeof ref === 'number' ? ref : await this.doc.getPageIndex(ref as Parameters<PdfDocument['getPageIndex']>[0]).catch(() => null);
      if (page === null) return null;
      const num = (v: unknown) => (typeof v === 'number' ? v : null);
      const left = mode?.name === 'XYZ' ? (num(args[0]) ?? 0) : 0;
      const top = mode?.name === 'XYZ' ? num(args[1]) : (mode?.name === 'FitH' || mode?.name === 'FitBH') ? num(args[0]) : null;
      if (top === null) return { page, y: 0 };
      const [, y] = (await this.doc.getPage(page + 1)).getViewport({ scale: 1 }).convertToViewportPoint(left, top);
      return { page, y };
    };
    const build = (nodes: typeof items): Promise<OutlineNode[]> => Promise.all((nodes ?? []).map(async (item) => {
      const id = `pdf-${seq++}`;
      const [target, children] = await Promise.all([place(item.dest).catch(() => null), build(item.items)]);
      return { id, title: item.title, children, open: () => { if (target) this.scrollToPage(target.page, target.y); }, ...(target ? { top: () => this.locate(target.page, target.y) } : {}) };
    }));
    return build(items);
  }
}

function PdfPageView({ session, index, size, scale, active }: { session: PdfSession; index: number; size: PageSize; scale: number; active: boolean }) {
  const canvasHost = useRef<HTMLDivElement>(null);
  const layerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const layer = layerRef.current;
    if (!active || !layer) return;
    let cancelled = false;
    let textLayer: InstanceType<PdfJsModule['TextLayer']> | null = null;
    void (async () => {
      const [page, content] = await Promise.all([session.doc.getPage(index + 1), session.textContent(index)]);
      if (cancelled) return;
      textLayer = new session.lib.TextLayer({ textContentSource: content, container: layer, viewport: page.getViewport({ scale: 1 }) });
      await textLayer.render();
      if (!cancelled) session.setLayer(index, layer);
    })().catch(() => {});
    return () => { cancelled = true; textLayer?.cancel(); layer.replaceChildren(); session.setLayer(index, null); };
  }, [active, index, session]);

  useEffect(() => {
    const host = canvasHost.current;
    if (!active || !host) return;
    let task: ReturnType<Awaited<ReturnType<PdfDocument['getPage']>>['render']> | null = null;
    let cancelled = false;
    void (async () => {
      const page = await session.doc.getPage(index + 1);
      if (cancelled) return;
      const viewport = page.getViewport({ scale });
      const ratio = Math.min(window.devicePixelRatio || 1, Math.sqrt(MAX_CANVAS_PIXELS / (viewport.width * viewport.height)));
      const canvas = document.createElement('canvas');
      canvas.width = Math.floor(viewport.width * ratio);
      canvas.height = Math.floor(viewport.height * ratio);
      task = page.render({ canvas, viewport, transform: ratio === 1 ? undefined : [ratio, 0, 0, ratio, 0, 0] });
      await task.promise;
      if (!cancelled) host.replaceChildren(canvas);
    })().catch(() => {});
    return () => { cancelled = true; task?.cancel(); };
  }, [active, index, scale, session]);

  useEffect(() => {
    if (active) return;
    canvasHost.current?.replaceChildren();
    void session.doc.getPage(index + 1).then((p) => p.cleanup()).catch(() => {});
  }, [active, index, session]);

  return (
    <div className="jx-pdfPage" data-page={index + 1} style={{ width: Math.floor(size.width * scale), height: Math.floor(size.height * scale), ['--total-scale-factor' as string]: scale }}>
      <div ref={canvasHost} className="jx-pdfPage-canvas" />
      <div ref={layerRef} className="textLayer" />
    </div>
  );
}

export function PdfViewer({ data, onError }: { data: Uint8Array; onError: (message: string) => void }) {
  const { tabId, zoom, reportFitScale } = useCanvasZoomTarget();
  const fullscreen = useCanvasPane((state) => state.isFullscreen) && !!tabId;
  const scrollerRef = useRef<HTMLDivElement>(null);
  const [session, setSession] = useState<PdfSession | null>(null);
  const [sizes, setSizes] = useState<PageSize[]>([]);
  const [avail, setAvail] = useState(0);
  const [visible, setVisible] = useState<ReadonlySet<number>>(new Set());
  const [current, setCurrent] = useState(1);
  const deck = fullscreen && sizes.length > 1 && sizes[0].width > sizes[0].height;
  const pad = deck ? 24 : 0;
  const anchor = useRef({ page: 0, ratio: 0 });
  const scrollToPage = useRef<(index: number, offsetY?: number) => void>(() => {});
  const locate = useRef<(index: number, offsetY: number) => number | null>(() => null);

  useEffect(() => {
    let cancelled = false;
    let destroy: (() => void) | undefined;
    openPdfDocument(data).then(async (opened) => {
      destroy = opened.destroy;
      if (cancelled) { destroy(); return; }
      const first = (await opened.doc.getPage(1)).getViewport({ scale: 1 });
      if (cancelled) return;
      setSizes(Array.from({ length: opened.doc.numPages }, () => ({ width: first.width, height: first.height })));
      setSession(new PdfSession(opened.lib, opened.doc, (i, y) => scrollToPage.current(i, y), (i, y) => locate.current(i, y)));
    }).catch((err: unknown) => { if (!cancelled) onError(previewErrorMessage(err, t('PDF 文件已损坏，无法显示'))); });
    return () => { cancelled = true; destroy?.(); };
  }, [data, onError]);

  useEffect(() => {
    const scroller = scrollerRef.current;
    if (!scroller) return;
    const observer = new ResizeObserver(() => setAvail(scroller.clientWidth - pad * 2));
    observer.observe(scroller);
    return () => observer.disconnect();
  }, [pad]);

  const ready = avail > 0;
  const firstWidth = sizes[0]?.width;
  useEffect(() => { if (ready && firstWidth) reportFitScale(Math.max(0.1, avail / firstWidth) / CSS_UNITS); }, [avail, firstWidth, ready, reportFitScale]);
  const scaleOf = useCallback((size: PageSize) => (zoom === 'fit' ? Math.max(0.1, avail / size.width) : zoom * CSS_UNITS), [avail, zoom]);

  useEffect(() => {
    if (!session) return;
    let cancelled = false;
    visible.forEach((index) => {
      void session.doc.getPage(index + 1).then((page) => {
        const { width, height } = page.getViewport({ scale: 1 });
        if (!cancelled) setSizes((prev) => (prev[index]?.width === width && prev[index]?.height === height ? prev : prev.map((s, i) => (i === index ? { width, height } : s))));
      });
    });
    return () => { cancelled = true; };
  }, [session, visible]);

  useEffect(() => {
    const scroller = scrollerRef.current;
    if (!scroller || !session) return;
    const observer = new IntersectionObserver((entries) => {
      setVisible((prev) => {
        const next = new Set(prev);
        entries.forEach((e) => { const i = Number((e.target as HTMLElement).dataset.page) - 1; if (e.isIntersecting) next.add(i); else next.delete(i); });
        return next;
      });
    }, { root: scroller, rootMargin: '150% 0px' });
    scroller.querySelectorAll('.jx-pdfPage').forEach((p) => observer.observe(p));
    return () => observer.disconnect();
  }, [session, sizes.length, ready]);

  const pageAt = useCallback((y: number) => {
    const pages = scrollerRef.current?.querySelectorAll<HTMLElement>('.jx-pdfPage');
    if (!pages?.length) return { index: 0, ratio: 0 };
    let lo = 0, hi = pages.length - 1;
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (pages[mid].offsetTop <= y) lo = mid; else hi = mid - 1; }
    return { index: lo, ratio: Math.max(0, (y - pages[lo].offsetTop) / pages[lo].offsetHeight) };
  }, []);

  const onScroll = useCallback(() => {
    const scroller = scrollerRef.current;
    if (!scroller) return;
    const top = pageAt(scroller.scrollTop + pad);
    anchor.current = { page: top.index, ratio: top.ratio };
    setCurrent(pageAt(scroller.scrollTop + scroller.clientHeight / 3).index + 1);
  }, [pad, pageAt]);

  const scaleKey = sizes.map(scaleOf).join(',');
  useLayoutEffect(() => {
    const scroller = scrollerRef.current;
    const page = scroller?.querySelectorAll<HTMLElement>('.jx-pdfPage')[anchor.current.page];
    if (scroller && page) scroller.scrollTop = page.offsetTop - pad + anchor.current.ratio * page.offsetHeight;
  }, [pad, scaleKey]);

  useEffect(() => {
    scrollToPage.current = (index, offsetY = 0) => {
      const scroller = scrollerRef.current, page = scroller?.querySelectorAll<HTMLElement>('.jx-pdfPage')[index], size = sizes[index];
      if (scroller && page) scroller.scrollTop = page.offsetTop - pad + (size ? offsetY * scaleOf(size) : 0);
    };
    locate.current = (index, offsetY) => {
      const page = scrollerRef.current?.querySelectorAll<HTMLElement>('.jx-pdfPage')[index], size = sizes[index];
      return page && size ? page.getBoundingClientRect().top + offsetY * scaleOf(size) : null;
    };
  }, [pad, scaleOf, sizes]);

  const canvasDoc = useMemo<CanvasDocument | null>(() => (session ? { find: session.find, outline: () => session.outline() } : null), [session]);
  useRegisterCanvasDocument(tabId, canvasDoc);
  const goToPage = useCallback((page: number) => scrollToPage.current(page - 1), []);
  useReportCanvasPages(tabId, current, sizes.length, goToPage);

  return (
    <div className={`jx-pdfViewer${deck ? ' is-deck' : ''}`}>
      {deck && session && (
        <nav className="jx-pdfThumbs" aria-label={t('页面')}>
          {Array.from({ length: sizes.length }, (_, i) => i + 1).map((page) => (
            <Thumbnail key={page} doc={session.doc} page={page} height={THUMB_WIDTH * sizes[0].height / sizes[0].width} active={page === current} onOpen={goToPage} />
          ))}
        </nav>
      )}
      <div ref={scrollerRef} className="jx-pdfViewer-scroll" data-canvas-scroller onScroll={onScroll}>
        {!session && <ViewerLoading />}
        {session && ready && (
          <div className="jx-pdfViewer-pages jx-canvas-fadeIn" style={{ gap: deck ? 20 : 1, padding: pad }}>
            {sizes.map((size, index) => <PdfPageView key={index} session={session} index={index} size={size} scale={scaleOf(size)} active={visible.has(index)} />)}
          </div>
        )}
      </div>
      {!tabId && sizes.length > 0 && (
        <div className="jx-pdfViewer-pageIndicator" aria-label={t('第 {page} 页，共 {total} 页', { page: current, total: sizes.length })}>
          {current} / {sizes.length}
        </div>
      )}
    </div>
  );
}

function Thumbnail({ doc, page, height, active, onOpen }: { doc: PdfDocument; page: number; height: number; active: boolean; onOpen: (page: number) => void }) {
  const ref = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (active) ref.current?.scrollIntoView({ block: 'nearest' }); }, [active]);
  useEffect(() => {
    const button = ref.current;
    if (!button) return;
    let cancelled = false;
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      observer.disconnect();
      void doc.getPage(page).then(async (source) => {
        const viewport = source.getViewport({ scale: THUMB_WIDTH * Math.min(2, window.devicePixelRatio || 1) / source.getViewport({ scale: 1 }).width });
        const canvas = document.createElement('canvas');
        canvas.width = viewport.width; canvas.height = viewport.height;
        await source.render({ canvas, viewport }).promise;
        if (!cancelled) button.replaceChildren(canvas);
      }).catch(() => {});
    }, { rootMargin: '200px 0px' });
    observer.observe(button);
    return () => { cancelled = true; observer.disconnect(); };
  }, [doc, page]);
  return <div className="jx-pdfThumb"><span>{page}</span>
    <button ref={ref} type="button" className="jx-pdfThumb-page" aria-label={t('第 {n} 页', { n: page })} aria-current={active || undefined} style={{ width: THUMB_WIDTH, height }} onClick={() => onOpen(page)} />
  </div>;
}
