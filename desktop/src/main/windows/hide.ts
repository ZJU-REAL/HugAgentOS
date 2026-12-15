// Hiding a window. Type-only electron import, so it is unit-testable.
import type { BrowserWindow } from 'electron';

/** Hiding a macOS full-screen window leaves its empty black space behind: leave full screen first. */
export function hideWindow(win: Pick<BrowserWindow, 'hide' | 'isFullScreen' | 'setFullScreen' | 'once' | 'isDestroyed'>): void {
  if (!win.isFullScreen()) return win.hide();
  win.once('leave-full-screen', () => { if (!win.isDestroyed()) win.hide(); });
  win.setFullScreen(false);
}
