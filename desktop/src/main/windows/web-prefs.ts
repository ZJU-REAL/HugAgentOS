// webPreferences shared by every shell window.
import type { WebPreferences } from 'electron';

/** Session windows (main, main-N, quickask): preload + default partition (shared zoom map). */
export function sessionWebPreferences(preloadPath: string): WebPreferences {
  return {
    contextIsolation: true,
    nodeIntegration: false,
    sandbox: true,
    webSecurity: true,
    preload: preloadPath,
  };
}

/**
 * Fixed-size dialogs (close confirm, update progress). Chromium zoom is per-origin within a
 * partition: an in-memory partition keeps the user's zoom off these windows.
 */
export function dialogWebPreferences(): WebPreferences {
  return { contextIsolation: true, nodeIntegration: false, sandbox: true, webSecurity: true, partition: 'hugagent-dialogs' };
}
