/**
 * One timer for the chat-wide status checks that only matter while someone is looking:
 * which chats run elsewhere (sidebar lights, run discovery, attaching server-started runs)
 * and which model questions are still waiting. Hidden pages make no requests; returning
 * to the page (visibilitychange or window focus) checks once right away.
 */
export const CHAT_STATUS_POLL_MS = 30_000;
/** Switching back fires visibilitychange and focus together: count them as one return. */
const RETURN_DEDUPE_MS = 2_000;

type Task = () => unknown;

const tasks = new Set<Task>();
let timer: ReturnType<typeof setInterval> | null = null;
let lastRun = 0;
let listening = false;

function pageVisible(): boolean {
  return typeof document === 'undefined' || document.visibilityState !== 'hidden';
}

function runAll(): void {
  lastRun = Date.now();
  tasks.forEach((task) => {
    try {
      void Promise.resolve(task()).catch(() => undefined);
    } catch {
      // one failing check must not stop the others
    }
  });
}

function startTimer(): void {
  if (timer !== null || !tasks.size || !pageVisible()) return;
  timer = setInterval(() => {
    if (pageVisible()) runAll();
  }, CHAT_STATUS_POLL_MS);
}

function stopTimer(): void {
  if (timer === null) return;
  clearInterval(timer);
  timer = null;
}

function onReturn(): void {
  if (!pageVisible()) {
    stopTimer();
    return;
  }
  // Restart so the next tick is a full interval after this check.
  stopTimer();
  startTimer();
  if (Date.now() - lastRun >= RETURN_DEDUPE_MS) runAll();
}

function listen(on: boolean): void {
  if (typeof window === 'undefined' || listening === on) return;
  listening = on;
  const method = on ? 'addEventListener' : 'removeEventListener';
  document[method]('visibilitychange', onReturn);
  window[method]('focus', onReturn);
}

/**
 * Run `task` on the shared chat status timer. The caller does its own first check;
 * the returned function unsubscribes.
 */
export function subscribeChatStatusPoll(task: Task): () => void {
  tasks.add(task);
  listen(true);
  startTimer();
  return () => {
    tasks.delete(task);
    if (tasks.size) return;
    stopTimer();
    listen(false);
  };
}
