import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { ChevronRight, List, LoaderCircle } from 'lucide-react';
import { t } from '../../../i18n';
import { IconButton } from '../../ui';
import { useCanvasPane } from '../useCanvasPane';
import { contentScroller, useCanvasDocument, usePaneSurface, type OutlineNode } from '../canvasDocument';
import { domOutline } from './domOutline';
import './CanvasOutline.css';

const READING_LINE = 48;
const PICK_SETTLE_MS = 800;

const contains = (node: OutlineNode, id: string | null): boolean => !!id && node.children.some((c) => c.id === id || contains(c, id));

function OutlineItem({ node, depth, activeId, onPick }: { node: OutlineNode; depth: number; activeId: string | null; onPick: (node: OutlineNode) => void }) {
  const [expanded, setExpanded] = useState(depth < 2);
  const hasChildren = node.children.length > 0;
  const active = node.id === activeId || (!expanded && contains(node, activeId));
  return (
    <li role="treeitem" aria-expanded={hasChildren ? expanded : undefined} aria-current={active ? 'location' : undefined}>
      <div className={`jx-canvasOutline-row${active ? ' is-active' : ''}`} style={{ paddingLeft: depth * 14 }}>
        <button type="button" className="jx-canvasOutline-link" title={node.title} onClick={() => onPick(node)}>{node.title || t('（无标题）')}</button>
        {hasChildren && <button type="button" tabIndex={-1} className={`jx-canvasOutline-toggle${expanded ? ' is-open' : ''}`}
          aria-label={expanded ? t('收起') : t('展开')} onClick={() => setExpanded((v) => !v)}><ChevronRight /></button>}
      </div>
      {hasChildren && expanded && (
        <ul role="group">{node.children.map((c) => <OutlineItem key={c.id} node={c} depth={depth + 1} activeId={activeId} onPick={onPick} />)}</ul>
      )}
    </li>
  );
}

function readingEntry(nodes: OutlineNode[], body: HTMLElement): string | null {
  const scroller = contentScroller(body), box = scroller.getBoundingClientRect();
  const atEnd = scroller.scrollTop > 0 && scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 2;
  const line = atEnd ? box.bottom - READING_LINE : box.top + READING_LINE;
  let current: string | null = null, first: string | null = null;
  const walk = (list: OutlineNode[]) => {
    for (const node of list) {
      const top = node.top?.();
      if (top != null) { first ??= node.id; if (top <= line) current = node.id; }
      walk(node.children);
    }
  };
  walk(nodes);
  return current ?? first;
}

export function CanvasOutline() {
  const tabId = useCanvasPane((s) => s.activeTabId);
  const openSeq = useCanvasPane((s) => s.openSeq);
  const doc = useCanvasDocument(tabId);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const navRef = useRef<HTMLElement>(null);
  const treeRef = useRef<HTMLUListElement>(null);
  const pickedAt = useRef(0);
  const [open, setOpen] = useState(false);
  const [result, setResult] = useState<{ provider: unknown; nodes: OutlineNode[] } | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const surface = usePaneSurface(buttonRef, open, `${tabId}:${openSeq}`);
  const body = surface?.body ?? null;
  const provider = doc?.outline ? doc : body;
  const nodes = result && result.provider === provider ? result.nodes : null;

  const pick = useCallback((node: OutlineNode) => { pickedAt.current = Date.now(); setActiveId(node.id); node.open(); }, []);
  const close = useCallback((refocus: boolean) => { setOpen(false); if (refocus) buttonRef.current?.focus(); }, []);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    if (doc?.outline) {
      void doc.outline().then((found) => { if (!cancelled) setResult({ provider: doc, nodes: found }); }, () => { if (!cancelled) setResult({ provider: doc, nodes: [] }); });
      return () => { cancelled = true; };
    }
    if (!body) return;
    const refresh = () => setResult({ provider: body, nodes: domOutline(body) });
    let timer = window.setTimeout(refresh, 0);
    const observer = new MutationObserver(() => { window.clearTimeout(timer); timer = window.setTimeout(refresh, 200); });
    observer.observe(body, { childList: true, subtree: true });
    return () => { cancelled = true; window.clearTimeout(timer); observer.disconnect(); };
  }, [body, doc, open]);

  useEffect(() => {
    if (!open || !body || !nodes) return;
    let frame = 0;
    const update = () => { frame = 0; if (Date.now() - pickedAt.current >= PICK_SETTLE_MS) setActiveId(readingEntry(nodes, body)); };
    const schedule = () => { if (!frame) frame = requestAnimationFrame(update); };
    update();
    body.addEventListener('scroll', schedule, { capture: true, passive: true });
    return () => { body.removeEventListener('scroll', schedule, { capture: true }); if (frame) cancelAnimationFrame(frame); };
  }, [body, nodes, open]);

  useEffect(() => {
    const tree = treeRef.current, row = tree?.querySelector<HTMLElement>('.jx-canvasOutline-row.is-active');
    if (!tree || !row) return;
    const rBox = row.getBoundingClientRect(), tBox = tree.getBoundingClientRect();
    if (rBox.top < tBox.top) tree.scrollTop -= tBox.top - rBox.top + 8;
    else if (rBox.bottom > tBox.bottom) tree.scrollTop += rBox.bottom - tBox.bottom + 8;
  }, [activeId]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Node;
      if (!navRef.current?.contains(target) && !buttonRef.current?.contains(target)) close(false);
    };
    document.addEventListener('pointerdown', onPointerDown, true);
    return () => document.removeEventListener('pointerdown', onPointerDown, true);
  }, [close, open]);

  const onKeyDown = (e: KeyboardEvent<HTMLElement>) => {
    if (e.key === 'Escape') { e.preventDefault(); close(true); return; }
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
    const links = Array.from(navRef.current?.querySelectorAll<HTMLButtonElement>('.jx-canvasOutline-link') ?? []);
    if (!links.length) return;
    e.preventDefault();
    const at = links.indexOf(document.activeElement as HTMLButtonElement);
    const next = e.key === 'Home' ? 0 : e.key === 'End' ? links.length - 1 : Math.max(0, Math.min(links.length - 1, at + (e.key === 'ArrowDown' ? 1 : -1)));
    links[next].focus();
  };

  return (
    <>
      <IconButton ref={buttonRef} label={t('目录')} icon={<List />} active={open} aria-expanded={open} onClick={() => setOpen((v) => !v)} />
      {open && surface && createPortal(
        <nav ref={navRef} className="jx-canvasPopover jx-canvasOutline" aria-label={t('目录')} data-find-skip onKeyDown={onKeyDown}>
          {nodes === null ? <div className="jx-canvasOutline-empty">{t('目录')}<LoaderCircle className="jx-viewerState-spin" /></div>
            : !nodes.length ? <div className="jx-canvasOutline-empty">{t('暂无目录')}</div>
            : <ul ref={treeRef} className="jx-canvasOutline-tree" role="tree">{nodes.map((n) => <OutlineItem key={n.id} node={n} depth={0} activeId={activeId} onPick={pick} />)}</ul>}
        </nav>,
        surface.pane,
      )}
    </>
  );
}
