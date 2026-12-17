// The HTML close confirmation (460×196), shown only after its page loaded.
import { BrowserWindow } from 'electron';
import type { Shell } from '../app/types.ts';
import { decideCloseConfirmNavigation } from '../navigation/policy.ts';
import { hideWindow } from './hide.ts';
import { dialogWebPreferences } from './web-prefs.ts';
import { fixedWindowOptions, windowSpecs } from './specs.ts';
import { CLOSE_CONFIRM } from '../constants.ts';


export function openCloseConfirm(shell: Shell, targetLabel: string, windows: Map<string, BrowserWindow>): void {
  const existing = windows.get(CLOSE_CONFIRM);
  if (existing && !existing.isDestroyed()) {
    existing.center();
    existing.show();
    existing.focus();
    return;
  }
  const win = new BrowserWindow({ ...fixedWindowOptions(windowSpecs['close-confirm'], shell.rt.brand.name), webPreferences: dialogWebPreferences() });
  win.removeMenu();
  windows.set(CLOSE_CONFIRM, win);
  win.once('closed', () => { if (windows.get(CLOSE_CONFIRM) === win) windows.delete(CLOSE_CONFIRM); });
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  win.on('page-title-updated', (event) => event.preventDefault());
  win.once('ready-to-show', () => {
    if (win.isDestroyed()) return;
    win.center();
    win.show();
    win.focus();
  });
  win.webContents.on('will-navigate', (event, url) => {
    const decision = decideCloseConfirmNavigation(url, shell.rt.port);
    if (decision.kind === 'allow') return;
    event.preventDefault();
    if (decision.kind !== 'decide') return;
    if (decision.remember) {
      try {
        shell.rt.prefs.saveCloseAction(decision.exit ? 'exit' : 'minimize');
      } catch (error) {
        shell.log('prefs', 'cannot save close_action', error);
      }
    }
    // Destroy the confirmation after hiding it so it can never reappear over a hidden main window.
    setImmediate(() => {
      if (!win.isDestroyed()) { win.hide(); win.destroy(); }
      if (decision.exit) shell.exit();
      else {
        const target = shell.windows.get(targetLabel);
        if (target) hideWindow(target);
      }
    });
  });
  void win.loadURL(shell.url('/__desktop/close-confirm')).catch((error) => shell.log('window', 'cannot load close confirm', error));
}
