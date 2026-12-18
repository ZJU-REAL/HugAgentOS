// Update progress: 460×168 progress window on the loopback page, not closable, minimizable.
// show() resolves once the page loaded and rejects after 15 s.
import { BrowserWindow } from 'electron';
import type { Shell } from '../app/types.ts';
import { isUpdateProgressUrl } from '../navigation/policy.ts';
import { fmt, uiStrings } from '../strings/ui.ts';
import { errorText } from '../util/errors.ts';
import { fixedWindowOptions, windowSpecs } from './specs.ts';
import { progressScript, type UpdateProgressState } from './update-progress-page.ts';
import { dialogWebPreferences } from './web-prefs.ts';
import { UPDATE_PROGRESS } from '../constants.ts';

const LOAD_TIMEOUT_MS = 15_000;

export function createUpdateProgress(shell: () => Shell) {
  let win: BrowserWindow | null = null;
  let ready: Promise<void> = Promise.resolve();

  function destroy(view: BrowserWindow): void {
    if (!view.isDestroyed()) { view.setClosable(true); view.destroy(); }
  }

  return {
    show(): Promise<void> {
      if (win && !win.isDestroyed()) { win.show(); return ready; }
      const s = shell();
      const view = new BrowserWindow({ ...fixedWindowOptions(windowSpecs.hug_updater_progress, s.rt.brand.name), webPreferences: dialogWebPreferences() });
      win = view;
      view.removeMenu();
      view.on('page-title-updated', (event) => event.preventDefault());
      view.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
      view.webContents.on('will-navigate', (event, url) => {
        if (!isUpdateProgressUrl(url, s.rt.port)) event.preventDefault();
      });
      view.once('closed', () => { if (win === view) win = null; });
      let timer: NodeJS.Timeout | undefined;
      const timeout = new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new Error('timeout')), LOAD_TIMEOUT_MS); });
      ready = Promise.race([view.loadURL(s.url('/__desktop/update-progress')), timeout])
        .finally(() => clearTimeout(timer))
        .catch((error: unknown) => {
          destroy(view);
          if (win === view) win = null;
          throw new Error(fmt(uiStrings.updateProgressLoadFailed, { error: errorText(error) }));
        });
      return ready;
    },
    set(state: UpdateProgressState): void {
      const view = win;
      if (!view) return;
      void ready.then(() => {
        if (!view.isDestroyed()) void view.webContents.executeJavaScript(progressScript(state)).catch(() => {});
      }, () => {});
    },
    close(): void {
      const view = win;
      win = null;
      if (view) destroy(view);
    },
    window: () => (win && !win.isDestroyed() ? win : null),
    label: UPDATE_PROGRESS,
  };
}
