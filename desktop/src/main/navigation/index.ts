// Every session window routes its navigations through the policy.
// Fails closed: without a listening proxy (port 0) nothing but about:blank is allowed.
import type { BrowserWindow, Event } from 'electron';
import type { Shell } from '../app/types.ts';
import { decideNavigation } from './policy.ts';
import { handleSentinel } from './sentinels.ts';

/** Returns true when the navigation may proceed. */
export function handleNavigation(shell: Shell, label: string, url: string): boolean {
  const decision = decideNavigation(url, shell.rt.port);
  if (decision.kind === 'allow') return true;
  if (decision.kind === 'sentinel') return handleSentinel(shell, label, decision.path, decision.query);
  // External navigation or same-origin login landing: clear the token, back to the idle login card.
  shell.rt.flows?.clearToLogin();
  return false;
}

export function installNavigation(shell: Shell, win: BrowserWindow, label: string): void {
  const guard = (event: Event, url: string, isMainFrame = true) => {
    if (!isMainFrame) return;
    if (!handleNavigation(shell, label, url)) event.preventDefault();
  };
  win.webContents.on('will-navigate', (event) => guard(event, event.url, event.isMainFrame));
  // Server redirects go through the same policy as navigations.
  win.webContents.on('will-redirect', (event) => guard(event, event.url, event.isMainFrame));
}
