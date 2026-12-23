import assert from 'node:assert/strict';
import { FakeClock } from './lib/ts-test-helpers';

/* Fake clock, timers and page visibility shared by both pollers. */
const clock = new FakeClock();
let visibilityState = 'visible';
const page = new EventTarget();
const documentEvents = new EventTarget();
const listen = (target: EventTarget) => ({
  addEventListener: target.addEventListener.bind(target),
  removeEventListener: target.removeEventListener.bind(target),
});
Object.assign(globalThis, {
  document: { documentElement: {}, get visibilityState() { return visibilityState; }, ...listen(documentEvents) },
  window: { ...listen(page), setTimeout: clock.set, clearTimeout: clock.clear },
  setInterval: (fn: () => void, every: number) => clock.set(fn, every, every),
  clearInterval: clock.clear,
});
Date.now = () => clock.now;
const setVisible = (visible: boolean) => {
  visibilityState = visible ? 'visible' : 'hidden';
  documentEvents.dispatchEvent(new Event('visibilitychange'));
};

const { createJobPoller } = await import('../src/components/chat/jobPolling');
const { subscribeChatStatusPoll, CHAT_STATUS_POLL_MS } = await import('../src/hooks/chatStatusPoll');

const MIN = 60_000;
function jobPoller(live: boolean) {
  const seen = { live, lists: 0, catchUps: 0 };
  const poller = createJobPoller({
    intervalMs: 5_000, tailIntervalMs: 15_000, watchMs: 10 * MIN,
    listLive: async () => { seen.lists += 1; return seen.live; },
    catchUp: async () => { seen.catchUps += 1; },
  });
  return { poller, seen };
}

// ── Job bar: a chat without jobs makes no periodic requests ──
{
  const { poller, seen } = jobPoller(false);
  await clock.advance(60 * MIN);
  assert.deepEqual([seen.lists, seen.catchUps], [0, 0]);
  // A run ended (or the stream saw run_job): one look, still nothing → back to silence.
  poller.wake();
  await clock.advance(30 * MIN);
  assert.deepEqual([seen.lists, seen.catchUps], [1, 0]);
  assert.equal(poller.active, false);
  poller.dispose();
}

// ── Job bar: polls while a job runs, pauses while hidden, stops after the watch window ──
{
  const { poller, seen } = jobPoller(true);
  poller.arm();
  await clock.advance(20_000);
  assert.deepEqual([seen.lists, seen.catchUps], [4, 4], 'live job → a look every 5 s');

  setVisible(false);
  poller.visibilityChanged();
  poller.wake();
  await clock.advance(10 * MIN);
  assert.equal(seen.lists, 4, 'hidden page → no requests, even for a job signal');
  setVisible(true);
  poller.visibilityChanged();
  await clock.flush();
  assert.equal(seen.lists, 5, 'returning to the page looks once right away');

  seen.live = false;
  await clock.advance(5_000);
  await clock.advance(10 * MIN);
  const tailLooks = seen.lists - 6;
  assert.ok(tailLooks >= 38 && tailLooks <= 41, `tail looks every 15 s, got ${tailLooks}`);
  assert.equal(poller.active, false, 'after the watch window the timer stops');

  poller.arm();
  poller.dispose();
  const disposed = seen.lists;
  await clock.advance(MIN);
  assert.equal(seen.lists, disposed);
}

// ── Shared chat status timer: one interval for all checks, paused while hidden ──
{
  const counts = [0, 0];
  const unsubscribe = counts.map((_, i) => subscribeChatStatusPoll(() => { counts[i] += 1; }));
  assert.equal(clock.pending, 1, 'both checks share one timer');
  await clock.advance(MIN);
  const looks = MIN / CHAT_STATUS_POLL_MS;
  assert.deepEqual(counts, [looks, looks]);

  setVisible(false);
  await clock.advance(10 * MIN);
  assert.deepEqual(counts, [looks, looks]);

  // Returning fires visibilitychange and focus together: one check, not two.
  setVisible(true);
  page.dispatchEvent(new Event('focus'));
  assert.deepEqual(counts, [looks + 1, looks + 1]);
  unsubscribe.forEach((off) => off());
  assert.equal(clock.pending, 0, 'no subscribers → no timer');
}

console.log('chat polling tests passed');
