// Per-window wiring shared by main, main-N and quick ask: navigation policy, zoom,
// drag regions, context menu, popup denial and the close behaviour.
import type { BrowserWindow, Event } from 'electron';
import { dragRegionCss, wantsDragRegions } from '../chrome/drag-regions.ts';
import { installContextMenu } from '../menu/context-menu.ts';
import { installNavigation } from '../navigation/index.ts';
import type { Shell } from '../app/types.ts';
import { isDesktopWindow } from './labels.ts';

export function attachShellWindow(shell: Shell, win: BrowserWindow, label: string): void {
  const wc = win.webContents;
  // Links never open new windows: deny every window.open / target=_blank.
  wc.setWindowOpenHandler(() => ({ action: 'deny' }));
  installNavigation(shell, win, label);
  shell.zoom.attach(win);
  installContextMenu(win);
  const css = dragRegionCss();
  wc.on('dom-ready', () => {
    if (wantsDragRegions(wc.getURL())) void wc.insertCSS(css).catch(() => {});
  });
  win.on('close', (event) => handleClose(shell, win, label, event));
  // Keep the page title out of the native title: windows keep the brand/quick-ask title.
  win.on('page-title-updated', (event) => event.preventDefault());
}

/** A desktop window's close request: hide, confirm or quit per the saved close action. */
export function handleClose(shell: Shell, win: BrowserWindow, label: string, event: Event): void {
  if (shell.isQuitting() || !isDesktopWindow(label)) return;
  const otherVisible = shell.windows.all().some((w) => isDesktopWindow(w.label) && w.label !== label && w.win.isVisible());
  if (otherVisible) {
    // Keep the original window as the tray/reopen anchor; extra windows can be destroyed.
    if (label === 'main') {
      event.preventDefault();
      win.hide();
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
  const decision = shell.rt.platform.onCloseRequested(win, pref);
  if (decision === 'hide' || decision === 'minimize-to-tray') win.hide();
  else if (decision === 'exit') shell.exit();
  else shell.windows.openCloseConfirm(label);
}
