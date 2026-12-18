// Shell-started navigation of a window to one of the shell's own pages. The load starts in the
// browser process, so a hung, crashed or error page cannot swallow it the way a script would.
// Such loads pass no will-navigate: callers only pass URLs the shell built itself.
import type { BrowserWindow, WebContents } from 'electron';
import { leavesWithoutAsking } from '../navigation/policy.ts';

/** `replace`: the page leaves no way back (session changes); `push`: Back returns (Cancel buttons). */
export type NavigationMode = 'push' | 'replace';

/** Chromium's net::ERR_ABORTED: a newer navigation or the page's beforeunload stopped the load. */
const ERR_ABORTED = -3;

/** The latest shell load per page, until it commits: navigation/unsaved runs it again once the user agrees to leave. */
const pending = new WeakMap<WebContents, () => void>();

/** Takes the shell load the page is objecting to in beforeunload, so it can be asked about and run again. */
export function takePendingLoad(wc: WebContents): (() => void) | undefined {
  const load = pending.get(wc);
  pending.delete(wc);
  return load;
}

/** Load `url` in `win`; rejects only when the load fails, not when something newer or the page stopped it. */
export function navigateWindow(win: BrowserWindow, url: string, mode: NavigationMode): Promise<void> {
  if (win.isDestroyed()) return Promise.resolve();
  const wc = win.webContents;
  return new Promise<void>((resolve, reject) => {
    const load = (): void => {
      // Settled either way, it no longer waits on the page (beforeunload is answered before the load settles).
      const settled = (): void => {
        if (pending.get(wc) === load) pending.delete(wc);
      };
      wc.loadURL(url).then(
        () => {
          settled();
          if (mode === 'replace' && !wc.isDestroyed()) wc.navigationHistory.clear();
          resolve();
        },
        (error: { errno?: number }) => {
          settled();
          if (error.errno === ERR_ABORTED) resolve();
          else reject(error as Error);
        },
      );
    };
    // Not registered, an objecting page is passed over (navigation/unsaved lets unclaimed loads through).
    if (!leavesWithoutAsking(url)) pending.set(wc, load);
    load();
  });
}
