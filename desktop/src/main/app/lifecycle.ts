// App run loop: Dock activate restores the main window, exit stops the local server first,
// relaunch for restart().
import { app, BrowserWindow, type RelaunchOptions } from 'electron';
import type { LocalServerManager } from '../contracts/index.ts';

/** Grace period for the local server's SIGTERM → 3 s → SIGKILL sequence. */
const STOP_TIMEOUT_MS = 8_000;

export interface Lifecycle {
  isQuitting(): boolean;
  exit(opts?: { relaunch?: boolean }): void;
  setLocalServer(server: LocalServerManager): void;
  /** Closes what outlives the process (socket files). app.exit() emits no 'will-quit' to do it on. */
  onExit(close: () => Promise<void> | void): void;
}

export function createLifecycle(
  log: (scope: string, message: string, error?: unknown) => void,
  relaunchOptions?: () => RelaunchOptions | undefined,
): Lifecycle {
  let quitting = false;
  let localServer: LocalServerManager | null = null;
  let relaunch = false;
  const closers: (() => Promise<void> | void)[] = [];

  async function stopAndExit(): Promise<void> {
    const timeout = new Promise<void>((resolve) => setTimeout(resolve, STOP_TIMEOUT_MS));
    const closed = Promise.all([
      localServer?.stop().catch((error) => log('local-server', 'stop on exit failed', error)),
      ...closers.map(async (close) => close()).map((done) => done.catch((error) => log('exit', 'cleanup failed', error))),
    ]);
    await Promise.race([closed, timeout]);
    if (relaunch) {
      const options = relaunchOptions?.();
      if (options) app.relaunch(options);
      else app.relaunch();
    }
    app.exit(0);
  }

  const lifecycle: Lifecycle = {
    isQuitting: () => quitting,
    exit(opts) {
      if (opts?.relaunch) relaunch = true;
      if (quitting) return;
      quitting = true;
      void stopAndExit();
    },
    setLocalServer(server) {
      localServer = server;
    },
    onExit(close) {
      closers.push(close);
    },
  };

  // Cmd+Q, the menu's Quit role, OS logout: route through the same stop-then-exit path.
  app.on('before-quit', (event) => {
    if (quitting) return;
    event.preventDefault();
    lifecycle.exit();
  });
  // The tray keeps the app alive after its windows close (closing is hide anyway).
  app.on('window-all-closed', () => {});
  return lifecycle;
}

/** macOS Reopen: with no visible windows, show the main window. */
export function installActivateRestore(showMain: () => void): void {
  app.on('activate', (_event, hasVisibleWindows) => {
    if (!hasVisibleWindows || BrowserWindow.getAllWindows().every((w) => !w.isVisible())) showMain();
  });
}
