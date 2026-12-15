// Every session window routes its navigations through the policy.
// Fails closed: without a listening proxy (port 0) nothing but about:blank is allowed.
import { app, type BrowserWindow, type Event } from 'electron';
import type { Shell } from '../app/types.ts';
import { decideNavigation } from './policy.ts';
import { handleSentinel } from './sentinels.ts';
import { guardUnsaved } from './unsaved.ts';

/** Returns true when the navigation may proceed. */
export function handleNavigation(shell: Shell, label: string, url: string): boolean {
  const decision = decideNavigation(url, shell.rt.port, shell.windows.get(label)?.webContents.getURL() ?? '');
  if (decision.kind === 'allow') return true;
  if (decision.kind === 'block') {
    shell.log('navigation', `blocked ${new URL(url).pathname}: not sent by a shell page`);
    return false;
  }
  if (decision.kind === 'sentinel') return handleSentinel(shell, label, decision.path, decision.query);
  // External navigation or same-origin login landing: clear the token, back to the idle login card.
  void shell.rt.flows?.logout();
  return false;
}

export function installNavigation(shell: Shell, win: BrowserWindow, label: string): void {
  const unsaved = guardUnsaved(shell, win, app.getLocale());
  const guard = (event: Event, url: string, isMainFrame: boolean) => {
    if (!isMainFrame) return;
    const objected = unsaved.objected();
    if (!handleNavigation(shell, label, url)) return event.preventDefault();
    // The session is already over on the way to the login card: nothing left to save.
    if (!objected || new URL(url).pathname === '/__desktop/login') return;
    event.preventDefault();
    unsaved.ask(() => void win.loadURL(url).catch((error) => shell.log('window', `cannot load ${url}`, error)));
  };
  win.webContents.on('will-navigate', (event) => guard(event, event.url, event.isMainFrame));
  // Server redirects go through the same policy as navigations.
  win.webContents.on('will-redirect', (event) => guard(event, event.url, event.isMainFrame));
}
