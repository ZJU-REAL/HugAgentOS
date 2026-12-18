// Pages with unsaved edits. Electron shows no "leave this page?" question: a `beforeunload` that
// objects silently cancels the navigation or close, the title-bar sentinels included.
import type { BrowserWindow, WebContents } from 'electron';
import type { Shell } from '../app/types.ts';
import { langOf, uiStrings } from '../strings/ui.ts';

export interface UnsavedGuard {
  /** Whether the page objected to the navigation now in will-navigate; asks once per objection. */
  objected(): boolean;
  /** Ask the user, then run `leave` if they agree to lose the edits. */
  ask(leave: () => void): void;
}

const reloading = new WeakSet<WebContents>();

/** Reload the page, asking first when it has unsaved edits. Works on a crashed page too. */
export function reloadPage(win: BrowserWindow): void {
  reloading.add(win.webContents);
  win.webContents.reload();
}

export function guardUnsaved(shell: Shell, win: BrowserWindow, locale: string): UnsavedGuard {
  const wc = win.webContents;
  let objection = false;
  let closing = false;
  const guard: UnsavedGuard = {
    objected() {
      const was = objection;
      objection = false;
      return was;
    },
    ask(leave) {
      const text = uiStrings.unsaved[langOf(locale)];
      void shell.host.confirm(shell.rt.brand.name, text.message, text.leave, text.stay).then((yes) => {
        if (yes && !win.isDestroyed()) leave();
      });
    },
  };
  // Registered after handleClose, so a prevented close (hide, confirm) does not count.
  win.on('close', (event) => { closing = !event.defaultPrevented; });
  wc.on('will-prevent-unload', (event) => {
    if (closing) {
      closing = false;
      guard.ask(() => win.destroy());
      return;
    }
    if (reloading.delete(wc)) {
      guard.ask(() => wc.reload());
      return;
    }
    // Let it through to will-navigate, which knows the destination.
    objection = true;
    event.preventDefault();
  });
  // Navigations the shell starts itself (loadURL, reload) pass no will-navigate.
  wc.on('did-navigate', () => {
    objection = false;
    reloading.delete(wc);
  });
  return guard;
}
