import { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { clampPanelWidth, useCanvasStore } from '../../stores/canvasStore';
import { t } from '../../i18n';

/** Drag (or arrow-key) the line between the conversation and the canvas. */
export function CanvasResizeHandle() {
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
