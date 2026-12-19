import { pageVisible } from '../../utils/pageVisibility';

interface JobPollerOptions {
  listLive: () => Promise<boolean>;
  catchUp: () => Promise<void>;
  intervalMs: number;
  tailIntervalMs: number;
  watchMs: number;
  now?: () => number;
  isVisible?: () => boolean;
  setTimer?: (fn: () => void, ms: number) => unknown;
  clearTimer?: (handle: unknown) => void;
}

interface JobPoller {
  wake: () => void;
  arm: () => void;
  visibilityChanged: () => void;
  dispose: () => void;
  readonly active: boolean;
}

export function createJobPoller(options: JobPollerOptions): JobPoller {
  const now = options.now ?? Date.now;
  const isVisible = options.isVisible ?? pageVisible;
  const setTimer = options.setTimer ?? ((fn: () => void, ms: number) => window.setTimeout(fn, ms));
  const clearTimer = options.clearTimer ?? ((handle: unknown) => window.clearTimeout(handle as number));

  let disposed = false, timer: unknown = null, inFlight = false, again = false, paused = false, lastLive = false, watchUntil = 0;
  const watching = () => now() < watchUntil;

  const schedule = () => {
    if (disposed || timer !== null || !watching()) return;
    if (!isVisible()) { paused = true; return; }
    timer = setTimer(() => { timer = null; void tick(); }, lastLive ? options.intervalMs : options.tailIntervalMs);
  };

  const tick = async (): Promise<void> => {
    if (disposed) return;
    if (!isVisible()) { paused = true; return; }
    if (inFlight) { again = true; return; }
    inFlight = true;
    try {
      try { lastLive = await options.listLive(); } catch { lastLive = false; }
      if (disposed) return;
      if (lastLive) watchUntil = now() + options.watchMs;
      if (watching()) try { await options.catchUp(); } catch { /* retry next look */ }
    } finally { inFlight = false; }
    if (disposed) return;
    if (again) { again = false; void tick(); return; }
    schedule();
  };

  return {
    wake() { if (!disposed && timer === null) void tick(); },
    arm() { if (disposed) return; lastLive = true; watchUntil = now() + options.watchMs; schedule(); },
    visibilityChanged() {
      if (disposed) return;
      if (isVisible()) { if (paused) { paused = false; if (timer === null) void tick(); } return; }
      if (timer !== null) { clearTimer(timer); timer = null; paused = true; }
    },
    dispose() { disposed = true; if (timer !== null) clearTimer(timer); timer = null; },
    get active() { return timer !== null || inFlight; },
  };
}
