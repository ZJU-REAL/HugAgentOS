import assert from 'node:assert/strict';

/* Fake clock, timers and page visibility shared by both pollers. */
let clock = 0;
let visible = true;
let nextId = 1;
const timeouts = new Map<number, { at: number; fn: () => void }>();
const intervals = new Map<number, { every: number; next: number; fn: () => void }>();
const docListeners = new Map<string, Set<() => void>>();
const winListeners = new Map<string, Set<() => void>>();

function on(map: Map<string, Set<() => void>>, type: string, fn: () => void) {
  if (!map.has(type)) map.set(type, new Set());
  map.get(type)!.add(fn);
}
function emit(map: Map<string, Set<() => void>>, type: string) {
  map.get(type)?.forEach((fn) => fn());
}

const g = globalThis as unknown as Record<string, unknown>;
g.document = {
  documentElement: {},
  get visibilityState() { return visible ? 'visible' : 'hidden'; },
  addEventListener: (type: string, fn: () => void) => on(docListeners, type, fn),
  removeEventListener: (type: string, fn: () => void) => docListeners.get(type)?.delete(fn),
};
g.window = {
  addEventListener: (type: string, fn: () => void) => on(winListeners, type, fn),
  removeEventListener: (type: string, fn: () => void) => winListeners.get(type)?.delete(fn),
  setTimeout: (fn: () => void, ms: number) => { const id = nextId++; timeouts.set(id, { at: clock + ms, fn }); return id; },
  clearTimeout: (id: number) => { timeouts.delete(id); },
};
g.setInterval = (fn: () => void, every: number) => { const id = nextId++; intervals.set(id, { every, next: clock + every, fn }); return id; };
g.clearInterval = (id: number) => { intervals.delete(id); };
Date.now = () => clock;

const flush = async () => { for (let i = 0; i < 20; i += 1) await Promise.resolve(); };

async function advance(ms: number) {
  const end = clock + ms;
  for (;;) {
    let due: { at: number; run: () => void } | null = null;
    for (const [id, t] of timeouts) {
      if (t.at <= end && (!due || t.at < due.at)) due = { at: t.at, run: () => { timeouts.delete(id); t.fn(); } };
    }
    for (const t of intervals.values()) {
      if (t.next <= end && (!due || t.next < due.at)) due = { at: t.next, run: () => { t.next += t.every; t.fn(); } };
    }
    if (!due) break;
    clock = due.at;
    due.run();
    await flush();
  }
  clock = end;
}

function setVisible(next: boolean) {
  visible = next;
  emit(docListeners, 'visibilitychange');
}

const { createJobPoller } = await import('../src/components/chat/jobPolling');
const { subscribeChatStatusPoll, CHAT_STATUS_POLL_MS } = await import('../src/hooks/chatStatusPoll');

const MIN = 60_000;
const opts = { intervalMs: 5_000, tailIntervalMs: 15_000, watchMs: 10 * MIN };

// ── Job bar: a chat without jobs makes no periodic requests ──
{
  let lists = 0;
  let catchUps = 0;
  const poller = createJobPoller({
    ...opts,
    listLive: async () => { lists += 1; return false; },
    catchUp: async () => { catchUps += 1; },
  });
  // The first load found nothing live, so nothing is armed: an hour passes silently.
  await advance(60 * MIN);
  assert.equal(lists, 0, 'no job → no list polling');
  assert.equal(catchUps, 0, 'no job → no chat detail polling');
  // A run ended (or the stream saw run_job): one look, still nothing → back to silence.
  poller.wake();
  await flush();
  assert.equal(lists, 1);
  assert.equal(poller.active, false);
  await advance(30 * MIN);
  assert.equal(lists, 1, 'an empty look does not start a timer');
  assert.equal(catchUps, 0);
  poller.dispose();
}

// ── Job bar: polls while a job runs, pauses while hidden, stops after the watch window ──
{
  let live = true;
  let lists = 0;
  let catchUps = 0;
  const poller = createJobPoller({
    ...opts,
    listLive: async () => { lists += 1; return live; },
    catchUp: async () => { catchUps += 1; },
  });
  poller.arm(); // first load saw a running job
  await advance(20_000);
  assert.equal(lists, 4, 'live job → a look every 5 s');
  assert.equal(catchUps, 4);

  setVisible(false);
  poller.visibilityChanged();
  await advance(10 * MIN);
  assert.equal(lists, 4, 'hidden page → no requests');

  setVisible(true);
  poller.visibilityChanged();
  await flush();
  assert.equal(lists, 5, 'returning to the page looks once right away');

  live = false; // the job ends
  await advance(5_000);
  assert.equal(lists, 6);
  // Tail: slower looks until the window (10 min after the job was last live) closes.
  const before = lists;
  await advance(10 * MIN);
  const tailLooks = lists - before;
  assert.ok(tailLooks >= 38 && tailLooks <= 41, `tail looks every 15 s, got ${tailLooks}`);
  const settled = lists;
  await advance(60 * MIN);
  assert.equal(lists, settled, 'after the watch window the timer stops');
  assert.equal(poller.active, false);
  poller.dispose();
}

// ── Job bar: a wake while hidden waits for the page to come back ──
{
  let lists = 0;
  const poller = createJobPoller({ ...opts, listLive: async () => { lists += 1; return true; }, catchUp: async () => {} });
  setVisible(false);
  poller.wake();
  await flush();
  assert.equal(lists, 0, 'hidden → the job signal is deferred');
  setVisible(true);
  poller.visibilityChanged();
  await flush();
  assert.equal(lists, 1, 'deferred look runs on return');
  poller.dispose();
  await advance(MIN);
  assert.equal(lists, 1, 'disposed poller stops');
}

// ── Shared chat status timer: one interval for all checks, paused while hidden ──
{
  let running = 0;
  let questions = 0;
  const offRunning = subscribeChatStatusPoll(() => { running += 1; });
  const offQuestions = subscribeChatStatusPoll(() => { questions += 1; });
  assert.equal(intervals.size, 1, 'both checks share one timer');
  await advance(MIN);
  assert.equal(running, MIN / CHAT_STATUS_POLL_MS);
  assert.equal(questions, MIN / CHAT_STATUS_POLL_MS);

  setVisible(false);
  assert.equal(intervals.size, 0, 'hidden → timer stopped');
  await advance(10 * MIN);
  assert.equal(running, 2);

  // Returning fires visibilitychange and focus together: one check, not two.
  visible = true;
  emit(docListeners, 'visibilitychange');
  emit(winListeners, 'focus');
  assert.equal(running, 3);
  assert.equal(questions, 3);
  assert.equal(intervals.size, 1);

  offRunning();
  offQuestions();
  assert.equal(intervals.size, 0, 'no subscribers → no timer');
  assert.equal(docListeners.get('visibilitychange')?.size ?? 0, 0);
}

{
  // Automation conversation discovery: fast only while a run is live or due within two minutes.
  const { automationRunsLive } = await import('../src/components/automation/automationUtils');
  const now = Date.parse('2026-12-08T12:00:00Z');
  const task = (extra: Record<string, unknown>) => ({ task_id: 't', status: 'active', run_count: 0, ...extra }) as never;
  assert.equal(automationRunsLive([], now), false);
  assert.equal(automationRunsLive([task({ next_run_at: '2026-12-08T13:00:00Z' })], now), false, 'due in an hour');
  assert.equal(automationRunsLive([task({ next_run_at: '2026-12-08T12:01:30Z' })], now), true, 'due in 90 s');
  assert.equal(automationRunsLive([task({ next_run_at: '2026-12-08T11:59:00Z' })], now), true, 'just overdue');
  assert.equal(automationRunsLive([task({ status: 'paused', next_run_at: '2026-12-08T12:01:00Z' })], now), false, 'paused');
  assert.equal(automationRunsLive([task({ latest_run: { run_id: 'r', status: 'running' } })], now), true, 'running');
  assert.equal(automationRunsLive([task({ latest_run: { run_id: 'r', status: 'pending' } })], now), true, 'queued');
  assert.equal(automationRunsLive([task({ latest_run: { run_id: 'r', status: 'success' } })], now), false, 'finished');
}

console.log('chat polling tests passed');
