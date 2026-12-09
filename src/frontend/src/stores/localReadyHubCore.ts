/**
 * One invalidation point for "the local execution plane just became usable".
 *
 * Desktop dual mode flips `localReady` / `capabilitiesReady` while the local service starts,
 * restarts or re-bridges the cloud identity. Modules used to subscribe to those flags one by
 * one and refetch on every change (both edges), so a local restart refetched everything twice.
 * The hub instead:
 * - fires only on a false→true rising edge (a falling edge needs no network: requests to
 *   an unready local plane fail before they are sent);
 * - debounces: rising edges inside `delayMs` of each other (capped at `maxWaitMs` from the
 *   first one) produce a single flush, and a handler registered for several kinds runs once;
 * - re-reads the signals at flush time and skips kinds that went down again meanwhile.
 * Handlers refresh only their local half; cloud data did not change because the local plane did.
 */
export type ReadyKind = 'local' | 'capabilities';
export type ReadySignals = Record<ReadyKind, boolean>;
type Handler = () => unknown;

export interface LocalReadyHubOptions {
  read: () => ReadySignals;
  delayMs?: number;
  maxWaitMs?: number;
  now?: () => number;
  setTimer?: (fn: () => void, ms: number) => unknown;
  clearTimer?: (handle: unknown) => void;
}

export interface LocalReadyHub {
  /** Register a refresh for one or more kinds. Returns the unsubscribe function. */
  on: (kinds: ReadyKind | ReadyKind[], handler: Handler) => () => void;
  /** Feed the current signals; call on every source-state change. */
  observe: () => void;
}

const KINDS: ReadyKind[] = ['local', 'capabilities'];

export function createLocalReadyHub({
  read,
  delayMs = 1500,
  maxWaitMs = 5000,
  now = Date.now,
  setTimer = (fn, ms) => setTimeout(fn, ms),
  clearTimer = (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
}: LocalReadyHubOptions): LocalReadyHub {
  const handlers = new Map<Handler, Set<ReadyKind>>();
  let previous = read();
  const pending = new Set<ReadyKind>();
  let firstEdgeAt = 0;
  let timer: unknown;

  const flush = () => {
    timer = undefined;
    const current = read();
    const kinds = [...pending].filter((kind) => current[kind]);
    pending.clear();
    if (!kinds.length) return;
    for (const [handler, wanted] of [...handlers]) {
      if (!kinds.some((kind) => wanted.has(kind))) continue;
      try {
        const result = handler();
        if (result && typeof (result as PromiseLike<unknown>).then === 'function') {
          Promise.resolve(result).catch(() => undefined);
        }
      } catch {
        // One failing refresh must not stop the others.
      }
    }
  };

  return {
    on(kinds, handler) {
      const wrapped: Handler = () => handler();
      handlers.set(wrapped, new Set(Array.isArray(kinds) ? kinds : [kinds]));
      return () => { handlers.delete(wrapped); };
    },
    observe() {
      const current = read();
      const rising = KINDS.filter((kind) => current[kind] && !previous[kind]);
      previous = current;
      if (!rising.length) return;
      const at = now();
      if (!pending.size) firstEdgeAt = at;
      rising.forEach((kind) => pending.add(kind));
      if (timer !== undefined) clearTimer(timer);
      const wait = Math.max(0, Math.min(delayMs, maxWaitMs - (at - firstEdgeAt)));
      timer = setTimer(flush, wait);
    },
  };
}
