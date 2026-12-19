import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { CheckOutlined, CopyOutlined } from '@ant-design/icons';
import { Button } from 'antd';
import { t } from '../../../i18n';
import { copyToClipboard } from '../../../utils/clipboard';
import { SelectionCard } from './SelectionCard';
import './SelectionToolbar.css';

export interface SelectionSnapshot { text: string; range: Range; container: HTMLElement; }
export interface SelectionAction { key: string; label: string; icon: ReactNode; run: (selection: SelectionSnapshot) => void; disabled?: boolean; hint?: string; }
export interface SelectionCompose { placeholder?: string; submitLabel?: string; onSubmit: (selection: SelectionSnapshot, request: string) => void; }
interface ToolbarPosition { x: number; y: number; below: boolean; }

const TOOLBAR_CLEARANCE = 56;
const VIEWPORT_MARGIN = 16;
const CARD_WIDTH = 340;
const CARD_CLEARANCE = 100;
const MARK = 'jx-selection';

function rangeInside(element: HTMLElement | null, range: Range) {
  if (!element || !(element.contains(range.startContainer) || element.contains(range.endContainer))) return false;
  const start = range.startContainer instanceof Element ? range.startContainer : range.startContainer.parentElement;
  return !start?.closest('[contenteditable="true"], textarea, input');
}

export function useSelectionToolbar({ actions, compose, enabled = true }: { actions: SelectionAction[]; compose?: SelectionCompose; enabled?: boolean }) {
  const [container, setContainer] = useState<HTMLElement | null>(null);
  const containerRef = useRef<HTMLElement | null>(null);
  const rangeRef = useRef<Range | null>(null);
  const pointerDownRef = useRef<{ x: number; y: number; hadSelection: boolean } | null>(null);
  const guardUntilRef = useRef(0);
  const shownRef = useRef(false);
  const cardRef = useRef<HTMLDivElement>(null);
  const textRef = useRef('');
  const copiedTimerRef = useRef<number | null>(null);
  const [position, setPosition] = useState<ToolbarPosition | null>(null);
  const [copied, setCopied] = useState(false);
  const composing = !!compose;

  const ref = useCallback((el: HTMLElement | null) => { containerRef.current = el; setContainer(el); }, []);
  const guard = () => { guardUntilRef.current = Date.now() + 80; };
  const hide = useCallback(() => { shownRef.current = false; rangeRef.current = null; setPosition(null); setCopied(false); }, []);
  const restoreRange = () => {
    const sel = window.getSelection();
    if (!rangeRef.current || !sel) return;
    sel.removeAllRanges(); sel.addRange(rangeRef.current);
  };

  const show = useCallback((fallback?: Range | null) => {
    const sel = window.getSelection();
    const live = sel && sel.rangeCount > 0 && !sel.isCollapsed ? sel.getRangeAt(0) : null;
    const range = (live ?? fallback)?.cloneRange() ?? null;
    if (!range || !range.toString().trim() || !rangeInside(containerRef.current, range)) { hide(); return; }
    const rect = range.getBoundingClientRect();
    if (!rect.width && !rect.height) { hide(); return; }
    rangeRef.current = range;
    if (live) textRef.current = sel?.toString() ?? '';
    const below = rect.top < (composing ? CARD_CLEARANCE : TOOLBAR_CLEARANCE);
    const margin = VIEWPORT_MARGIN + (composing ? CARD_WIDTH / 2 : 0);
    const x = Math.min(Math.max(rect.left + rect.width / 2, margin), window.innerWidth - margin);
    shownRef.current = true; guard();
    setPosition({ x, y: below ? rect.bottom + 12 : rect.top - 12, below });
  }, [composing, hide]);

  useLayoutEffect(() => {
    if (!position || !rangeRef.current) return;
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed) { guard(); restoreRange(); }
  }, [position]);

  useEffect(() => {
    if (!container || !enabled) return;
    const onMouseDown = (e: MouseEvent) => {
      if (e.button !== 0) return;
      const sel = window.getSelection();
      const cur = sel && sel.rangeCount > 0 && !sel.isCollapsed ? sel.getRangeAt(0) : null;
      pointerDownRef.current = { x: e.clientX, y: e.clientY, hadSelection: !!cur && rangeInside(container, cur) };
    };
    const onMouseUp = (e: MouseEvent) => {
      const down = pointerDownRef.current;
      pointerDownRef.current = null;
      if (down?.hadSelection && Math.abs(e.clientX - down.x) <= 3 && Math.abs(e.clientY - down.y) <= 3) {
        guardUntilRef.current = 0; window.getSelection()?.removeAllRanges(); hide(); return;
      }
      const sel = window.getSelection();
      const captured = sel && sel.rangeCount > 0 && !sel.isCollapsed ? sel.getRangeAt(0).cloneRange() : null;
      if (captured) guard();
      window.setTimeout(() => show(captured), 0);
    };
    container.addEventListener('mousedown', onMouseDown);
    container.addEventListener('mouseup', onMouseUp);
    return () => { container.removeEventListener('mousedown', onMouseDown); container.removeEventListener('mouseup', onMouseUp); };
  }, [container, enabled, hide, show]);

  useEffect(() => {
    const onSelectionChange = () => {
      const sel = window.getSelection();
      if (cardRef.current?.contains(document.activeElement)) return;
      if ((!sel || sel.isCollapsed) && shownRef.current && Date.now() >= guardUntilRef.current) hide();
    };
    const follow = () => { if (shownRef.current && rangeRef.current) show(rangeRef.current); };
    const onPointerDown = (e: PointerEvent) => {
      if (shownRef.current && cardRef.current?.contains(document.activeElement) && !cardRef.current.contains(e.target as Node)) hide();
    };
    const onKeyDown = (e: KeyboardEvent) => { if (e.key === 'Escape' && shownRef.current) hide(); };
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('keydown', onKeyDown);
    document.addEventListener('selectionchange', onSelectionChange);
    window.addEventListener('scroll', follow, true);
    window.addEventListener('resize', follow);
    return () => {
      if (copiedTimerRef.current) window.clearTimeout(copiedTimerRef.current);
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('keydown', onKeyDown);
      document.removeEventListener('selectionchange', onSelectionChange);
      window.removeEventListener('scroll', follow, true);
      window.removeEventListener('resize', follow);
    };
  }, [hide, show]);

  useEffect(() => {
    if (!composing || !position || !rangeRef.current || typeof Highlight === 'undefined') return undefined;
    CSS.highlights.set(MARK, new Highlight(rangeRef.current));
    return () => { CSS.highlights.delete(MARK); };
  }, [composing, position]);

  const copy = async (selection: SelectionSnapshot) => {
    const ok = await copyToClipboard(selection.text);
    restoreRange();
    if (!ok) return;
    setCopied(true);
    if (copiedTimerRef.current) window.clearTimeout(copiedTimerRef.current);
    copiedTimerRef.current = window.setTimeout(() => { setCopied(false); copiedTimerRef.current = null; }, 1800);
  };

  const trigger = (e: React.MouseEvent, run: (selection: SelectionSnapshot) => void) => {
    e.preventDefault(); e.stopPropagation(); guard(); restoreRange();
    const range = rangeRef.current, c = containerRef.current;
    const text = (window.getSelection()?.toString() || textRef.current || range?.toString() || '').trim();
    if (range && c && text) run({ text, range, container: c });
  };

  const runAction = (action: SelectionAction) => (selection: SelectionSnapshot) => {
    action.run(selection); hide(); window.getSelection()?.removeAllRanges();
  };

  const overlay = enabled && position ? createPortal(compose ? (
    <div ref={cardRef} className={`jx-selectionPopover${position.below ? ' jx-selectionPopover--below' : ''}`} style={{ left: position.x, top: position.y }} role="toolbar" aria-label={t('选中内容操作')}>
      <SelectionCard placeholder={compose.placeholder} submitLabel={compose.submitLabel} onSubmit={(request) => {
        const range = rangeRef.current, c = containerRef.current;
        if (range && c) runAction({ key: 'compose', label: '', icon: null, run: (sel) => compose.onSubmit(sel, request) })({ text: textRef.current.trim(), range, container: c });
      }}>
        {actions.map((a) => <Button key={a.key} type="text" size="small" disabled={a.disabled} title={a.hint} data-action={a.key} onMouseDown={(e) => trigger(e, runAction(a))}>{a.label}</Button>)}
        <Button type="text" size="small" onMouseDown={(e) => trigger(e, (sel) => void copy(sel))}>{copied ? t('已复制') : t('复制')}</Button>
      </SelectionCard>
    </div>
  ) : (
    <div className={`jx-selectionToolbar${position.below ? ' jx-selectionToolbar--below' : ''}`} style={{ left: position.x, top: position.y }} role="toolbar" aria-label={t('选中内容操作')}>
      <button type="button" className={`jx-selectionToolbarBtn${copied ? ' copied' : ''}`} title={copied ? t('已复制') : t('复制')} onMouseDown={(e) => trigger(e, (sel) => void copy(sel))}>
        <span className="jx-selectionToolbarIcon">{copied ? <CheckOutlined /> : <CopyOutlined />}</span>
        <span className="jx-selectionToolbarLabel">{copied ? t('已复制') : t('复制')}</span>
      </button>
      {actions.map((a) => (
        <button key={a.key} type="button" className="jx-selectionToolbarBtn" title={a.hint ?? a.label} disabled={a.disabled} aria-disabled={a.disabled || undefined} data-action={a.key}
          onMouseDown={(e) => (a.disabled ? e.preventDefault() : trigger(e, runAction(a)))}>
          <span className="jx-selectionToolbarIcon">{a.icon}</span>
          <span className="jx-selectionToolbarLabel">{a.label}</span>
        </button>
      ))}
    </div>
  ), document.body) : null;

  return { ref, toolbar: overlay };
}
