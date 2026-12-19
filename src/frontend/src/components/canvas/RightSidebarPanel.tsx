import { useCanvasPane } from './useCanvasPane';
import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { useCanvasStore } from '../../stores/canvasStore';
import { CanvasPaneContext } from './CanvasPaneContext';
import { useCanvasPaneId } from './useCanvasPane';
import { CanvasLauncher } from './CanvasLauncher';
import { useCanvasLauncherStore } from './canvasLauncherStore';

import { t } from '../../i18n';

import { ContentErrorBoundary } from '../common';
import { SubagentSidebarPanel } from './SubagentSidebarPanel';
import { CanvasPanel } from './CanvasPanel';
import { CanvasFrame } from './CanvasFrame';
import { useCallback } from 'react';
import { createPortal } from 'react-dom';
import { clampPanelWidth } from '../../stores/canvasStore';
import { ViewerMessage } from '../file/viewer';
import { PluginCanvasPanel } from './PluginCanvasPanel';
import { SideChatPanel } from './SideChatPanel';
import { canvasRenderer } from './customCanvasRegistry';

export function RightSidebarPanel() {
  // 走 useCanvasPane：退出动画期间保持分屏形态，不在收起时先塌成单栏
  const isSplit = useCanvasPane(s => s.isSplit);
  const focusPane = useCanvasStore(s => s.focusPane);
  const root = useRef<HTMLDivElement>(null);
  const cleanup = useRef<(() => void) | null>(null);
  const [fraction, setFraction] = useState(.5);
  const [dragging, setDragging] = useState(false);
  const [width, setWidth] = useState(0);
  const minimum = Math.max(.2, Math.min(.5, 200 / (width || 400)));
  const clamp = (value: number) => Math.max(minimum, Math.min(1 - minimum, value));
  useEffect(() => {
    const element = root.current;
    if (!element) return;
    const observer = new ResizeObserver(entries => setWidth(entries[0].contentRect.width));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  useEffect(() => () => cleanup.current?.(), []);
  useEffect(() => { if (!isSplit) cleanup.current?.(); }, [isSplit]);
  return <div ref={root} className={'jx-canvasSplit' + (isSplit ? ' is-split' : '')}
    style={{ '--canvas-split': clamp(fraction) } as CSSProperties}>
    <CanvasResizeHandle />
    <section className="jx-canvasSplit-pane" aria-label={t('左侧分屏')}
      onPointerDownCapture={() => focusPane('primary')} onFocusCapture={() => focusPane('primary')}>
      <CanvasPaneContext.Provider value="primary"><CanvasPane /></CanvasPaneContext.Provider>
    </section>
    {isSplit && <>
      <div className="jx-canvasSplit-divider" role="separator" aria-orientation="vertical"
        aria-label={t('调整分屏大小')} aria-valuemin={Math.round(minimum * 100)} aria-valuemax={Math.round((1 - minimum) * 100)}
        aria-valuenow={Math.round(clamp(fraction) * 100)} tabIndex={0}
        onKeyDown={event => {
          if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
          event.preventDefault();
          setFraction(value => event.key === 'Home' ? minimum : event.key === 'End' ? 1 - minimum
            : clamp(value + (event.key === 'ArrowLeft' ? -.05 : .05)));
        }}
        onPointerDown={event => {
          event.preventDefault();
          const rect = root.current?.getBoundingClientRect();
          if (!rect) return;
          const move = (e: PointerEvent) => setFraction(clamp((e.clientX - rect.left) / rect.width));
          const stop = () => {
            window.removeEventListener('pointermove', move);
            window.removeEventListener('pointerup', stop);
            window.removeEventListener('pointercancel', stop);
            setDragging(false); cleanup.current = null;
          };
          cleanup.current?.(); cleanup.current = stop; setDragging(true);
          window.addEventListener('pointermove', move);
          window.addEventListener('pointerup', stop);
          window.addEventListener('pointercancel', stop);
        }} onDoubleClick={() => setFraction(.5)} />
      <section className="jx-canvasSplit-pane" aria-label={t('右侧分屏')}
        onPointerDownCapture={() => focusPane('secondary')} onFocusCapture={() => focusPane('secondary')}>
        <CanvasPaneContext.Provider value="secondary"><CanvasPane /></CanvasPaneContext.Provider>
      </section>
    </>}
    {dragging && <div className="jx-canvasSplit-mask" />}
  </div>;
}

function CanvasPane() {
  const pane = useCanvasPaneId();
  const explicitLauncher = useCanvasLauncherStore(s => s.open && s.pane === pane);
  const dismiss = useCanvasLauncherStore(s => s.dismiss);
  const activeTabId = useCanvasPane(s => s.activeTabId);
  const launcherOpen = explicitLauncher || activeTabId === null;
  useEffect(() => {
    const launcher = useCanvasLauncherStore.getState();
    if (launcher.pane === pane) dismiss();
  }, [activeTabId, dismiss, pane]);

  return <div className={'jx-canvasWorkspace' + (launcherOpen ? ' is-launching' : '')}>
    <div className="jx-canvasWorkspace-current" inert={launcherOpen || undefined}><SidebarContent /></div>
    {launcherOpen && <CanvasLauncher />}
  </div>;
}

function SidebarContent() {
  const activeView = useCanvasPane((state) => state.activeView);
  const artifact = useCanvasPane((state) => state.artifact);
  const activeTabId = useCanvasPane((state) => state.activeTabId);

  // key=页签 id：切换页签必须换一份面板实例，否则上一份的预览状态（xlsx 编辑缓冲、
  // 画布视口、加载中的 blob）会漏到新页签上。
  if (activeView === 'file' && artifact) return <CanvasPanel key={activeTabId} />;
  const guarded = (label: string, message: string, panel: ReactNode) => (
    <ContentErrorBoundary resetKey={activeTabId || ''} fallback={<CanvasFrame label={label}><ViewerMessage text={message} /></CanvasFrame>}>
      {panel}
    </ContentErrorBoundary>
  );
  if (activeView === 'subagent') return guarded(t('子智能体'), t('暂无执行记录'), <SubagentSidebarPanel key={activeTabId} />);
  if (activeView === 'plugin') return <PluginCanvasPanel key={activeTabId} />;
  if (activeView === 'sideChat') return guarded(t('侧边对话'), t('侧边对话加载失败'), <SideChatPanel key={activeTabId} />);
  if (activeView === 'custom') return <CustomCanvasPanel key={activeTabId} />;
  // No evolution view: what a turn learned is now shown, and edited, inline on
  // the card itself. A side panel could only restate it one click further away.
  // 没有页签（activeView === 'empty'）时 CanvasPane 一定盖着启动页，这里无需兜底内容
  return null;
}

function CustomCanvasPanel() {
  const target = useCanvasPane((state) => state.customTarget);
  const View = target ? canvasRenderer(target.renderer)?.component : undefined;
  const missing = <ViewerMessage text={t('内容加载失败')} />;
  return <CanvasFrame label={target?.title}>
    <div className="jx-canvas-body">
      {View ? <ContentErrorBoundary resetKey={target?.renderer || ''} fallback={missing}><View /></ContentErrorBoundary> : missing}
    </div>
  </CanvasFrame>;
}

function CanvasResizeHandle() {
  const handleRef = useRef<HTMLDivElement>(null);
  const cleanupRef = useRef<(() => void) | null>(null);
  const [dragging, setDragging] = useState(false);
  useEffect(() => () => cleanupRef.current?.(), []);

  const currentWidth = () => handleRef.current?.parentElement?.clientWidth || 700;
  const resize = useCallback((width: number) => {
    const available = handleRef.current?.closest('.jx-appMainLayout')?.clientWidth ?? window.innerWidth;
    useCanvasStore.getState().setPanelWidth(clampPanelWidth(width, available));
  }, []);

  const startDrag = (event: React.MouseEvent) => {
    event.preventDefault();
    const startX = event.clientX;
    const startWidth = currentWidth();
    const onMove = (move: MouseEvent) => resize(startWidth + startX - move.clientX);
    const onUp = () => {
      document.removeEventListener('mousemove', onMove);
      document.removeEventListener('mouseup', onUp);
      document.body.style.userSelect = '';
      setDragging(false);
      cleanupRef.current = null;
    };
    cleanupRef.current?.();
    cleanupRef.current = onUp;
    document.body.style.userSelect = 'none';
    setDragging(true);
    document.addEventListener('mousemove', onMove);
    document.addEventListener('mouseup', onUp);
  };

  return <>
    <div ref={handleRef} className="jx-canvas-dragHandle" role="separator" aria-orientation="vertical"
      aria-label={t('右侧面板')} tabIndex={0} onMouseDown={startDrag}
      onKeyDown={event => {
        if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
        event.preventDefault();
        resize(currentWidth() + (event.key === 'ArrowLeft' ? 32 : -32));
      }} />
    {/* iframes inside the canvas would otherwise swallow mousemove mid-drag */}
    {dragging && createPortal(<div className="jx-canvas-dragMask" />, document.body)}
  </>;
}
