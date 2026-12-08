/**
 * Timer for the job bar. It runs only while the chat has a live job, or during the short
 * catch-up window after one ends; a chat without jobs makes no periodic requests.
 * Hidden pages pause and look once when they become visible again.
 */
export interface JobPollerOptions {
  /** One look at the live job list. Resolves true when a job is still pending or running. */
  listLive: () => Promise<boolean>;
  /** Pull turns the server wrote on its own (progress and delivery turns). */
  catchUp: () => Promise<void>;
  /** Delay between looks while a job is live. */
  intervalMs: number;
  /** Delay between looks after the last job ended, until the watch window closes. */
  tailIntervalMs: number;
  /** How long to keep watching after a job was last seen live. */
  watchMs: number;
  now?: () => number;
  isVisible?: () => boolean;
  setTimer?: (fn: () => void, ms: number) => unknown;
  clearTimer?: (handle: unknown) => void;
}

export interface JobPoller {
  /** Look now (a job may have just started). Ignored while a look is already scheduled. */
  wake: () => void;
  /** Live jobs are already known (from the first load): keep watching, look after one interval. */
  arm: () => void;
  /** Call on visibilitychange. */
  visibilityChanged: () => void;
  dispose: () => void;
  /** A look is scheduled or running (for tests). */
  readonly active: boolean;
}

function pageVisible(): boolean {
  return typeof document === 'undefined' || document.visibilityState !== 'hidden';
}

export function createJobPoller(options: JobPollerOptions): JobPoller {
  const now = options.now ?? Date.now;
  const isVisible = options.isVisible ?? pageVisible;
  const setTimer = options.setTimer ?? ((fn: () => void, ms: number) => window.setTimeout(fn, ms));
  const clearTimer = options.clearTimer ?? ((handle: unknown) => window.clearTimeout(handle as number));

  let disposed = false;
  let timer: unknown = null;
  let inFlight = false;
  let again = false;
  let paused = false;
  let lastLive = false;
  let watchUntil = 0;

  const watching = () => now() < watchUntil;

  const schedule = () => {
    if (disposed || timer !== null || !watching()) return;
    if (!isVisible()) {
      paused = true;
      return;
    }
    timer = setTimer(() => {
      timer = null;
      void tick();
    }, lastLive ? options.intervalMs : options.tailIntervalMs);
  };

  const tick = async (): Promise<void> => {
    if (disposed) return;
    if (!isVisible()) {
      paused = true;
      return;
    }
    if (inFlight) {
      again = true;
      return;
    }
    inFlight = true;
    try {
      try {
        lastLive = await options.listLive();
      } catch {
        lastLive = false; // keep the current window; a failed look never opens a new one
      }
      if (disposed) return;
      if (lastLive) watchUntil = now() + options.watchMs;
      if (watching()) {
        try { await options.catchUp(); } catch { /* next look retries */ }
      }
    } finally {
      inFlight = false;
    }
    if (disposed) return;
    if (again) {
      again = false;
      void tick();
      return;
    }
    schedule();
  };

  return {
    wake() {
      if (disposed || timer !== null) return;
      void tick();
    },
    arm() {
      if (disposed) return;
      lastLive = true;
      watchUntil = now() + options.watchMs;
      schedule();
    },
    visibilityChanged() {
      if (disposed) return;
      if (isVisible()) {
        if (!paused) return;
        paused = false;
        if (timer === null) void tick();
        return;
      }
      if (timer !== null) {
        clearTimer(timer);
        timer = null;
        paused = true;
      }
    },
    dispose() {
      disposed = true;
      if (timer !== null) clearTimer(timer);
      timer = null;
    },
    get active() {
      return timer !== null || inFlight;
    },
  };
}
