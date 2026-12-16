// The brand's URL scheme (JX_PROTOCOL_SCHEME, default hugagent://) only focuses the running app;
// credentials arrive over the bound HTTPS polling, never through the protocol.
import { app } from 'electron';
import { parseUrl } from '../navigation/policy.ts';

/**
 * Registered before 'ready' so a cold-start macOS open-url is not lost; URLs queue until
 * bootstrap installs the session handler. Only URLs of `scheme` reach the handler.
 */
export function createDeepLinks(scheme: string) {
  const queued: string[] = [];
  let handler: ((url: string) => void) | null = null;
  const deliver = (url: string) => {
    if (parseUrl(url)?.protocol !== `${scheme}:`) return;
    if (handler) handler(url);
    else queued.push(url);
  };
  app.on('open-url', (event, url) => {
    event.preventDefault();
    deliver(url);
  });
  return {
    /** Deliver the scheme's URLs among a launch's arguments (Windows/Linux pass the link in argv). */
    deliverFromArgv(argv: string[]) {
      for (const arg of argv) deliver(arg);
    },
    setHandler(next: (url: string) => void) {
      handler = next;
      for (const url of queued.splice(0)) next(url);
    },
    register(atRuntime: boolean, log: (scope: string, message: string, error?: unknown) => void) {
      if (!atRuntime || app.isPackaged) return;
      // Dev builds on Windows/Linux register at runtime; installers register packaged builds.
      try {
        app.setAsDefaultProtocolClient(scheme, process.execPath, [app.getAppPath()]);
      } catch (error) {
        log('deep-link', 'cannot register protocol', error);
      }
    },
  };
}
export type DeepLinks = ReturnType<typeof createDeepLinks>;
