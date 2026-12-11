// hugagent:// only focuses the running app; credentials arrive
// over the bound HTTPS polling, never through the protocol.
import { app } from 'electron';

export const PROTOCOL = 'hugagent';

export function deepLinksIn(argv: string[]): string[] {
  return argv.filter((arg) => arg.startsWith(`${PROTOCOL}://`));
}

/**
 * Registered before 'ready' so a cold-start macOS open-url is not lost; URLs queue until
 * bootstrap installs the session handler.
 */
export function createDeepLinks() {
  const queued: string[] = [];
  let handler: ((url: string) => void) | null = null;
  const deliver = (url: string) => (handler ? handler(url) : void queued.push(url));
  app.on('open-url', (event, url) => {
    event.preventDefault();
    deliver(url);
  });
  return {
    deliver,
    setHandler(next: (url: string) => void) {
      handler = next;
      for (const url of queued.splice(0)) next(url);
    },
    register(atRuntime: boolean, log: (scope: string, message: string, error?: unknown) => void) {
      if (!atRuntime || app.isPackaged) return;
      // Dev builds on Windows/Linux register at runtime; installers register packaged builds.
      try {
        app.setAsDefaultProtocolClient(PROTOCOL, process.execPath, [app.getAppPath()]);
      } catch (error) {
        log('deep-link', 'cannot register protocol', error);
      }
    },
  };
}
export type DeepLinks = ReturnType<typeof createDeepLinks>;
