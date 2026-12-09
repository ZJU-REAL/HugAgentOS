import assert from 'node:assert/strict';
import { createLocalReadyHub, type ReadySignals } from '../src/stores/localReadyHubCore';
import { capabilityCheckSignal, markUserGestureForTest, setHybridDual } from '../src/api/core';

// ── Fake clock ────────────────────────────────────────────────────────────
let clock = 0;
let nextId = 1;
const timers = new Map<number, { at: number; fn: () => void }>();
const setTimer = (fn: () => void, ms: number) => { const id = nextId++; timers.set(id, { at: clock + ms, fn }); return id; };
const clearTimer = (id: unknown) => { timers.delete(id as number); };
function advance(ms: number) {
  const end = clock + ms;
  for (;;) {
    const due = [...timers.entries()].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
    if (!due) break;
    timers.delete(due[0]);
    clock = due[1].at;
    due[1].fn();
  }
  clock = end;
}

function setup(initial: ReadySignals = { local: false, capabilities: false }) {
  let signals = { ...initial };
  const hub = createLocalReadyHub({
    read: () => signals, delayMs: 1000, maxWaitMs: 4000, now: () => clock, setTimer, clearTimer,
  });
  const set = (next: Partial<ReadySignals>) => { signals = { ...signals, ...next }; hub.observe(); };
  return { hub, set };
}

// Rising edge only; debounced.
{
  const { hub, set } = setup();
  let local = 0;
  hub.on('local', () => { local++; });
  set({ local: true });
  assert.equal(local, 0, 'nothing runs before the debounce window ends');
  advance(999);
  assert.equal(local, 0);
  advance(1);
  assert.equal(local, 1, 'one refresh after the rising edge');
  set({ local: false });
  advance(5000);
  assert.equal(local, 1, 'a falling edge never refreshes');
  set({ local: false });
  set({ local: false });
  advance(5000);
  assert.equal(local, 1, 'unchanged frames never refresh');
}

// A local restart (true → false → true → false → true) inside the window is one refresh.
{
  const { hub, set } = setup({ local: true, capabilities: true });
  let local = 0;
  hub.on('local', () => { local++; });
  set({ local: false });
  set({ local: true });
  advance(500);
  set({ local: false });
  set({ local: true });
  advance(1000);
  assert.equal(local, 1, 'flapping inside the window collapses into one refresh');
}

// The plane went down again before the flush: skip, nothing to refresh against.
{
  const { hub, set } = setup();
  let local = 0;
  hub.on('local', () => { local++; });
  set({ local: true });
  advance(300);
  set({ local: false });
  advance(2000);
  assert.equal(local, 0, 'a kind that is down at flush time is skipped');
}

// Continuous flapping cannot postpone the refresh past maxWait.
{
  const { hub, set } = setup();
  let local = 0;
  hub.on('local', () => { local++; });
  for (let i = 0; i < 6; i++) {
    set({ local: true });
    advance(800);
    if (i < 5) set({ local: false });
  }
  assert.ok(local >= 1, 'maxWait bounds the debounce');
  assert.ok(local <= 2, 'still far fewer refreshes than flips');
}

// Kinds: handlers only run for their kind; a handler on both kinds runs once per flush.
{
  const { hub, set } = setup();
  const calls = { local: 0, capabilities: 0, both: 0 };
  hub.on('local', () => { calls.local++; });
  hub.on('capabilities', () => { calls.capabilities++; });
  hub.on(['local', 'capabilities'], () => { calls.both++; });
  set({ local: true });
  advance(200);
  set({ capabilities: true });
  advance(1000);
  assert.deepEqual(calls, { local: 1, capabilities: 1, both: 1 }, 'both edges in one window → one flush');
  set({ capabilities: false });
  set({ capabilities: true });
  advance(1000);
  assert.deepEqual(calls, { local: 1, capabilities: 2, both: 2 }, 'a capabilities edge leaves local handlers alone');
}

// Already ready at creation is not an edge; unsubscribe works; a throwing handler is isolated.
{
  const { hub, set } = setup({ local: true, capabilities: false });
  let local = 0;
  let after = 0;
  const off = hub.on('local', () => { local++; });
  hub.on('local', () => { throw new Error('boom'); });
  hub.on('local', () => Promise.reject(new Error('async boom')));
  hub.on('local', () => { after++; });
  hub.observe();
  advance(2000);
  assert.equal(local, 0, 'initial ready state is not a rising edge');
  set({ local: false });
  set({ local: true });
  advance(1000);
  assert.equal(local, 1);
  assert.equal(after, 1, 'a failing handler does not stop the others');
  off();
  set({ local: false });
  set({ local: true });
  advance(1000);
  assert.equal(local, 1, 'unsubscribed handler no longer runs');
  assert.equal(after, 2);
}

// ── Capability sync-check signal (api/core.ts) ────────────────────────────
{
  setHybridDual(false);
  markUserGestureForTest(Date.now());
  assert.equal(capabilityCheckSignal('/v1/chats', undefined, true, false), null, 'non-dual never checks');
  setHybridDual(true);
  assert.equal(capabilityCheckSignal('/v1/chats', undefined, true, false), 'activity', 'user request offers a check');
  assert.equal(capabilityCheckSignal('/v1/chats', { background: true }, true, false), null, 'background polls never check');
  assert.equal(capabilityCheckSignal('/v1/chats', undefined, true, true), null, 'local requests never check');
  assert.equal(capabilityCheckSignal('/v1/chats', undefined, false, false), null, 'failed requests never check');
  markUserGestureForTest(Date.now() - 60_000);
  assert.equal(capabilityCheckSignal('/v1/chats', undefined, true, false), null, 'an idle window never checks');
  assert.equal(capabilityCheckSignal('/v1/plugins/marketplace/x/install', { method: 'POST', background: true }, true, false),
    'force', 'a completed cloud capability edit forces a check, even without a gesture');
  assert.equal(capabilityCheckSignal('/v1/catalog/skills/a', { method: 'PATCH' }, true, true), null,
    'a local capability edit cannot change the cloud manifest');
  assert.equal(capabilityCheckSignal('/v1/catalog/kb/a', { method: 'PATCH' }, true, false), null, 'knowledge bases are not capabilities');
  assert.equal(capabilityCheckSignal('/v1/agents/responses', { method: 'POST' }, true, false), null, 'agent responses are not edits');
  assert.equal(capabilityCheckSignal('/v1/catalog', { method: 'GET' }, true, false), null, 'reads are not edits');
  setHybridDual(false);
}

console.log('local-ready hub and capability-check signal tests passed');
