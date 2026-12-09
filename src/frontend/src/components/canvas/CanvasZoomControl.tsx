import { useEffect, useRef } from 'react';
import { Dropdown } from 'antd';
import { Minus, Plus } from 'lucide-react';
import { t } from '../../i18n';
import { DockButton, DockGroup } from '../file/viewer';
import { IconButton } from '../ui';
import { useCanvasPane } from './useCanvasPane';
import {
  clampZoom, resolveZoom, stepZoom, useCanvasZoom, useCanvasZoomable, useCanvasZoomStore,
} from './canvasZoom';

/**
 * Dock zoom control for the pane's current tab: the current percentage opens the choices.
 * Images (`expanded`) are mostly zoomed, so there the steps are always out.
 * Also owns Ctrl/⌘ + wheel over this pane, and Ctrl/⌘ + = / − / 0 while focus
 * is inside it (or nothing is focused and the pointer is over it), so browser
 * zoom keeps working everywhere else, including the other pane of a split.
 */
export function CanvasZoomControl({ expanded = false, hidden = false }: { expanded?: boolean; hidden?: boolean }) {
  // 经 useCanvasPane 取页签：面板退出动画期间保持关闭前的页签，缩放不会中途跳变
  const tabId = useCanvasPane((s) => s.activeTabId);
  const zoomable = useCanvasZoomable(tabId);
  const zoom = useCanvasZoom(tabId);
  const fitScale = useCanvasZoomStore((s) => (tabId ? s.fitScaleByTab[tabId] : undefined));
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const paneEl = rootRef.current?.closest<HTMLElement>('.jx-canvas');
    if (!zoomable || !tabId || !paneEl) return;
    let hovered = paneEl.matches(':hover');
    const onEnter = () => { hovered = true; };
    const onLeave = () => { hovered = false; };
    const onWheel = (event: WheelEvent) => {
      if (!(event.ctrlKey || event.metaKey)) return;
      event.preventDefault();
      // Trackpad pinch arrives as small ctrl+wheel deltas; scale continuously.
      const delta = event.deltaMode === WheelEvent.DOM_DELTA_LINE ? event.deltaY * 16 : event.deltaY;
      // Store the unrounded scale: rounding each step would swallow slow pinches.
      useCanvasZoomStore.getState().setZoom(tabId, clampZoom(resolveZoom(tabId) * Math.exp(-delta * 0.0025)));
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey) return;
      // Focus inside the pane owns the shortcut. Hover only counts while nothing
      // else holds focus, so the chat input and the other split pane keep theirs.
      const active = document.activeElement;
      const idle = !active || active === document.body;
      if (!paneEl.contains(active) && !(hovered && idle)) return;
      if (event.key === '=' || event.key === '+') stepZoom(tabId, 1);
      else if (event.key === '-' || event.key === '_') stepZoom(tabId, -1);
      else if (event.key === '0') useCanvasZoomStore.getState().setZoom(tabId, 'fit');
      else return;
      event.preventDefault();
      event.stopImmediatePropagation();
    };
    paneEl.addEventListener('pointerenter', onEnter);
    paneEl.addEventListener('pointerleave', onLeave);
    paneEl.addEventListener('wheel', onWheel, { passive: false });
    window.addEventListener('keydown', onKeyDown, true);
    return () => {
      paneEl.removeEventListener('pointerenter', onEnter);
      paneEl.removeEventListener('pointerleave', onLeave);
      paneEl.removeEventListener('wheel', onWheel);
      window.removeEventListener('keydown', onKeyDown, true);
    };
  }, [tabId, zoomable]);

  if (!zoomable || !tabId) return null;
  const isFit = zoom === 'fit';
  const percent = Math.round((isFit ? fitScale ?? 1 : zoom) * 100);
  const setZoom = useCanvasZoomStore.getState().setZoom;
  const label = t('当前缩放 {percent}%', { percent });
  return <div ref={rootRef} className="jx-canvasZoom" hidden={hidden}>
    {expanded ? <DockGroup label={t('缩放')}>
      <IconButton label={t('缩小')} icon={<Minus />} onClick={() => stepZoom(tabId, -1)} />
      <DockButton aria-label={label} onClick={() => setZoom(tabId, 1)}>{percent}%</DockButton>
      <IconButton label={t('放大')} icon={<Plus />} onClick={() => stepZoom(tabId, 1)} />
      <DockButton active={isFit} onClick={() => setZoom(tabId, 'fit')}>{t('适应宽度')}</DockButton>
    </DockGroup> : <Dropdown trigger={['click']} placement="top" menu={{ selectable: true, selectedKeys: isFit ? ['fit'] : [], items: [
      { key: 'in', label: t('放大'), extra: '⌘ +', onClick: () => stepZoom(tabId, 1) },
      { key: 'out', label: t('缩小'), extra: '⌘ −', onClick: () => stepZoom(tabId, -1) },
      { key: 'full', label: '100%', onClick: () => setZoom(tabId, 1) },
      { key: 'fit', label: t('适应宽度'), extra: '⌘ 0', onClick: () => setZoom(tabId, 'fit') },
    ] }}>
      <DockButton aria-label={label}>{percent}%</DockButton>
    </Dropdown>}
  </div>;
}
