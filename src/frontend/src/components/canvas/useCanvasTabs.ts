import { useEffect } from 'react';
import { useCanvasStore } from '../../stores/canvasStore';
import { useCanvasLauncherStore } from './canvasLauncherStore';
import { useCanvasGuard } from './useCanvasGuard';
import { useCanvasPane, useCanvasPaneId } from './useCanvasPane';

/**
 * Tab and panel actions of one pane. Only the tab on screen is mounted and can hold edits, so
 * anything that unmounts it (switch, close, collapse, merge) asks first.
 */
export function useCanvasTabs() {
  const pane = useCanvasPaneId();
  const { tabs, activeTabId, isSplit, isFullscreen } = useCanvasPane();
  const launcherShown = useCanvasLauncherStore(s => s.open && s.pane === pane);
  const guard = useCanvasGuard();
  const store = useCanvasStore.getState;
  const launcher = useCanvasLauncherStore.getState;

  useEffect(() => {
    if (!isFullscreen || pane !== 'primary') return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') useCanvasStore.getState().setCanvasFullscreen(false);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isFullscreen, pane]);

  const close = (id: string) => {
    if (id === activeTabId) guard(() => store().closeTab(id));
    else store().closeTab(id);
  };
  const closeMany = (ids: string[]) => {
    const run = () => ids.forEach(id => store().closeTab(id));
    if (activeTabId && ids.includes(activeTabId)) guard(run); else run();
  };
  const toggleSplit = () => { if (isSplit) guard(store().toggleSplit, 'all'); else store().toggleSplit(); };

  return {
    pane, tabs, activeTabId, isSplit, isFullscreen, close, toggleSplit,
    launcherOpen: launcherShown || activeTabId === null,
    activate: (id: string) => {
      if (id === activeTabId) { launcher().dismiss(); return; }
      guard(() => { launcher().dismiss(); store().activateTab(id, pane); });
    },
    closeOthers: (id: string) => closeMany(tabs.filter(tab => tab.id !== id).map(tab => tab.id)),
    closeAll: () => closeMany(tabs.map(tab => tab.id)),
    move: (id: string) => guard(() => store().moveTab(id, pane === 'primary' ? 'secondary' : 'primary'), 'all'),
    openLauncher: () => launcher().show(pane),
    closeLauncher: () => {
      if (activeTabId) launcher().dismiss();
      else guard(isSplit ? store().toggleSplit : store().closeCanvas, 'all');
    },
    toggleFullscreen: () => store().toggleCanvasFullscreen(),
    collapse: () => guard(store().closeCanvas, 'all'),
  };
}
