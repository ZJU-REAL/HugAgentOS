// Per-window wiring shared by main, main-N and quick ask: navigation policy, zoom,
// context menu, popup denial and the close behaviour. Drag regions are page CSS: the shell's
// title bars in desktop/shared/chrome, the SPA's in src/frontend/src/styles/desktop-window.css.
import type { BrowserWindow, Event } from 'electron';
import { installContextMenu } from '../menu/context-menu.ts';
import { installNavigation } from '../navigation/index.ts';
import type { Shell } from '../app/types.ts';
import { createAuthPopupPolicy } from './auth-popup.ts';
import { hideWindow } from './hide.ts';
import { isDesktopWindow } from './labels.ts';

export function attachShellWindow(shell: Shell, win: BrowserWindow, label: string): void {
  const wc = win.webContents;
  if (isDesktopWindow(label)) {
    // Allow at most one isolated external HTTPS popup per desktop window for OAuth/SSO.
    const popups = createAuthPopupPolicy({
      log: (scope, message) => shell.log(scope, message),
      parentWindow: win,
    });
    wc.setWindowOpenHandler((details) => popups.handleWindowOpen(details));
    wc.on('did-create-window', (child) => popups.attachPopup(child));
    win.once('closed', () => popups.dispose());
  } else {
    // Non-desktop shell windows (e.g. quick ask) never open popups.
    wc.setWindowOpenHandler(() => ({ action: 'deny' }));
  }
  shell.zoom.attach(win);
  installContextMenu(win);
  recoverFromCrash(shell, win);
  win.on('close', (event) => handleClose(shell, win, label, event));
  installNavigation(shell, win, label);
  // Keep the page title out of the native title: windows keep the brand/quick-ask title.
  win.on('page-title-updated', (event) => event.preventDefault());
}

const CRASH_LOOP_MS = 10_000;

/** A dead renderer leaves a blank window that runs no script: load the page again, once per crash. */
function recoverFromCrash(shell: Shell, win: BrowserWindow): void {
  let last = -Infinity;
  win.webContents.on('render-process-gone', (_event, details) => {
    if (details.reason === 'clean-exit' || shell.isQuitting()) return;
    shell.log('window', `page process gone (${details.reason})`);
    const looping = Date.now() - last < CRASH_LOOP_MS;
    last = Date.now();
    if (!looping) setImmediate(() => { if (!win.isDestroyed()) win.webContents.reload(); });
  });
}

/** A desktop window's close request: hide, confirm or quit per the saved close action. */
function handleClose(shell: Shell, win: BrowserWindow, label: string, event: Event): void {
  if (shell.isQuitting() || !isDesktopWindow(label)) return;
  const otherVisible = shell.windows.all().some((w) => isDesktopWindow(w.label) && w.label !== label && w.win.isVisible());
  if (otherVisible) {
    // Keep the original window as the tray/reopen anchor; extra windows can be destroyed.
    if (label === 'main') {
      event.preventDefault();
      hideWindow(win);
    }
    return;
  }
  event.preventDefault();
  let pref: 'minimize' | 'exit' | null = null;
  try {
    pref = shell.rt.prefs.loadCloseAction();
  } catch (error) {
    shell.log('prefs', 'cannot read close_action', error);
  }
  const decision = shell.rt.platform.onCloseRequested(pref);
  if (decision === 'hide') hideWindow(win);
  else if (decision === 'exit') shell.exit();
  else shell.windows.openCloseConfirm(label);
}
