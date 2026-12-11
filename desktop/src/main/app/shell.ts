// Composes the Shell object every ui-shell module receives.
import { BrowserWindow, dialog } from 'electron';
import { dispatchForWindow } from '../menu/actions.ts';
import { createWindowRegistry } from '../windows/registry.ts';
import { createZoomController } from '../windows/zoom.ts';
import { isSessionWindow } from '../windows/labels.ts';
import { createShellHost, okLabel } from './shell-host.ts';
import type { Lifecycle } from './lifecycle.ts';
import type { Shell, ShellRuntime } from './types.ts';

export function log(scope: string, message: string, error?: unknown): void {
  const detail = error instanceof Error ? `: ${error.message}` : error !== undefined ? `: ${String(error)}` : '';
  console.error(`[${scope}] ${message}${detail}`);
}

export function createShell(rt: ShellRuntime, lifecycle: Lifecycle): Shell {
  let shell: Shell;
  const get = () => shell;
  const windows = createWindowRegistry(get);
  const zoom = createZoomController(
    rt.prefs,
    () => windows.all().filter(({ label }) => isSessionWindow(label)).map(({ win }) => win),
    (message, error) => log('zoom', message, error),
  );
  const origin = () => `http://127.0.0.1:${rt.port}`;
  shell = {
    rt,
    windows,
    zoom,
    host: createShellHost(get),
    dispatch(id, label) {
      dispatchForWindow(shell, id, label ?? windows.activeDesktopLabel());
    },
    exit: (opts) => lifecycle.exit(opts),
    isQuitting: () => lifecycle.isQuitting(),
    url: (path) => `${origin()}${path.startsWith('/') ? path : `/${path}`}`,
    homeUrl: () => `${origin()}/`,
    loginIdleUrl: () => `${origin()}/__desktop/login`,
    waitingUrl: () => `${origin()}/__desktop/login?waiting=1`,
    async info(message, title) {
      const parent = BrowserWindow.getFocusedWindow();
      const options = { type: 'info' as const, title: title ?? rt.brand.name, message, buttons: [okLabel()] };
      await (parent ? dialog.showMessageBox(parent, options) : dialog.showMessageBox(options));
    },
    async pickFolder(parent) {
      const options = { properties: ['openDirectory' as const, 'createDirectory' as const] };
      const result = parent && !parent.isDestroyed() ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options);
      return result.canceled ? null : (result.filePaths[0] ?? null);
    },
    log,
  };
  return shell;
}
