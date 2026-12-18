// User zoom applied to every session window, persisted in prefs.json,
// re-applied after each page load; Chromium's own zoom gestures are disabled.
import type { BrowserWindow } from 'electron';
import type { Prefs } from '../contracts/index.ts';
import type { ZoomController } from '../app/types.ts';
import { sanitizeZoom, steppedZoom } from './zoom-steps.ts';
import { DEFAULT_ZOOM } from '../constants.ts';

export function createZoomController(prefs: Prefs, sessionWindows: () => BrowserWindow[], log: (m: string, e?: unknown) => void): ZoomController {
  let zoom = DEFAULT_ZOOM;
  try {
    zoom = sanitizeZoom(prefs.loadUiZoom());
  } catch (error) {
    log('cannot read ui_zoom', error);
  }

  function apply(win: BrowserWindow): void {
    if (win.isDestroyed()) return;
    win.webContents.setZoomFactor(zoom);
  }

  return {
    current: () => zoom,
    adjust(delta: number) {
      zoom = delta === 0 ? DEFAULT_ZOOM : steppedZoom(zoom, delta);
      const value = zoom;
      // Ctrl+wheel fires repeatedly: persist off the current tick.
      setImmediate(() => {
        try { prefs.saveUiZoom(value); } catch (error) { log('cannot save ui_zoom', error); }
      });
      for (const win of sessionWindows()) apply(win);
    },
    attach(win: BrowserWindow) {
      const wc = win.webContents;
      // Pinch is off; Ctrl+wheel only emits 'zoom-changed' (Electron never zooms by itself), and menu.js handles it.
      void wc.setVisualZoomLevelLimits(1, 1).catch(() => {});
      wc.on('did-finish-load', () => apply(win));
      apply(win);
    },
  };
}
