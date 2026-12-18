// webPreferences shared by every shell window.
import type { WebPreferences } from 'electron';

/** Session windows (main, main-N, quickask): default partition (shared zoom map), no preload. */
export function sessionWebPreferences(): WebPreferences {
  return {
    contextIsolation: true,
    nodeIntegration: false,
    sandbox: true,
    webSecurity: true,
  };
}

/**
 * Fixed-size dialogs (close confirm, update progress). Chromium zoom is per-origin within a
 * partition: an in-memory partition keeps the user's zoom off these windows.
 */
export function dialogWebPreferences(): WebPreferences {
  return { contextIsolation: true, nodeIntegration: false, sandbox: true, webSecurity: true, partition: 'hugagent-dialogs' };
}
